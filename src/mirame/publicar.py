"""Publicar un análisis para compartirlo con un enlace y una contraseña.

Mírame sigue siendo local. Publicar es opcional: sube el reporte y el video de un
análisis a un servicio «Mírame Publica» (un proyecto aparte, `mirame-publica`)
y devuelve un enlace. Quien lo recibe lo abre en cualquier navegador y escribe la
contraseña. El enlace y la contraseña van por separado: la contraseña nunca forma
parte del enlace ni se guarda en la carpeta del análisis.

Sin la dirección del servicio y la clave de publicador en Ajustes, nada de esto
se usa y Mírame se comporta como siempre.

Solo usa la biblioteca estándar. El servicio responde con un «plan de subida»:
una lista de partes, cada una con la dirección a la que hay que enviarla. Aquí se
sigue la lista sin saber qué almacén hay detrás.

Estado: `publicacion.json` en la carpeta del análisis, con el enlace, el
identificador y las huellas de lo que se subió.
"""

from __future__ import annotations

import hashlib
import json
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

from . import biblioteca, config, reporte
from .progreso import Progreso

ARCHIVO_ESTADO = "publicacion.json"
REPORTE = "reporte.html"
VIDEO = "video.mp4"
RUTA_API = "/api/v1/publicaciones"
RUTA_LIMITES = "/api/v1/limites"
RUTA_SALUD = "/salud"
AGENTE = "mirame"
ESPERA_API = 60          # segundos por petición al servicio
ESPERA_PARTE = 600       # segundos por parte subida
INTENTOS = 4             # por petición, ante fallos pasajeros
PAUSA = 3                # segundos entre intentos, multiplicados por el número de intento
PASAJEROS = (408, 429, 500, 502, 503, 504)
ENLACE_VENCIDO = (401, 403)   # el enlace de una parte dejó de valer: se pide el plan de nuevo
BLOQUE_HUELLA = 1 << 20
ETAPA_PREPARAR = "Preparando la publicación"
ETAPA_SUBIR = "Subiendo el análisis"
ETAPA_ACTIVAR = "Activando el enlace"


class ErrorPublicar(RuntimeError):
    """No se pudo publicar, actualizar o despublicar. El mensaje es para mostrarlo tal cual."""


class FaltaConfiguracion(ErrorPublicar):
    """Falta la dirección del servicio o la clave de publicador."""


class NoPublicado(ErrorPublicar):
    """El análisis no está publicado, o el servicio ya no lo tiene."""


# ---------------------------------------------------------------- estado local
def estado(carpeta: Path) -> dict | None:
    """Lo que se sabe de la publicación de este análisis, o None si no está publicado."""
    try:
        datos = json.loads((carpeta / ARCHIVO_ESTADO).read_text())
    except (OSError, json.JSONDecodeError):
        return None
    return datos if isinstance(datos, dict) and datos.get("id") else None


def resumen(carpeta: Path) -> dict | None:
    """Para la biblioteca: el enlace, las fechas y si el reporte cambió desde que se publicó."""
    datos = estado(carpeta)
    if datos is None:
        return None
    local = carpeta / REPORTE
    cambio = local.exists() and local.stat().st_mtime > float(datos.get("reporte_modificado") or 0)
    return {
        "enlace": datos.get("enlace"),
        "pendiente": bool(datos.get("pendiente")),
        "actualizado": datos.get("actualizado"),
        "caduca": datos.get("caduca"),
        "sesion_horas": datos.get("sesion_horas"),
        "con_cambios": bool(cambio),
    }


def _guardar_estado(carpeta: Path, datos: dict) -> None:
    ruta = carpeta / ARCHIVO_ESTADO
    tmp = ruta.with_suffix(".tmp")
    tmp.write_text(json.dumps(datos, ensure_ascii=False, indent=2) + "\n")
    tmp.replace(ruta)


# ---------------------------------------------------------------- servicio
class _Servicio:
    """Las peticiones al servicio, con la clave de publicador."""

    def __init__(self, url: str, clave: str):
        self.url = url.rstrip("/")
        self.clave = clave

    def pedir(self, metodo: str, ruta: str, cuerpo: dict | None = None, con_clave: bool = True) -> dict:
        datos = None if cuerpo is None else json.dumps(cuerpo).encode()
        cabeceras = {"User-Agent": AGENTE, "Accept": "application/json"}
        if con_clave:
            cabeceras["Authorization"] = f"Bearer {self.clave}"
        if datos is not None:
            cabeceras["Content-Type"] = "application/json"
        pedido = urllib.request.Request(self.url + ruta, data=datos, method=metodo, headers=cabeceras)
        respuesta = _enviar(pedido, ESPERA_API, f"el servicio ({self.url})")
        return json.loads(respuesta) if respuesta else {}


def _enviar(pedido: urllib.request.Request, espera: int, destino: str) -> bytes:
    """Envía y devuelve el cuerpo. Reintenta los fallos pasajeros; los demás, los explica."""
    ultimo = ""
    for intento in range(1, INTENTOS + 1):
        try:
            with urllib.request.urlopen(pedido, timeout=espera) as r:  # noqa: S310 — la dirección la configura el usuario
                return r.read()
        except urllib.error.HTTPError as e:
            cuerpo = e.read()
            if e.code in PASAJEROS and intento < INTENTOS:
                ultimo = f"HTTP {e.code}"
                time.sleep(PAUSA * intento)
                continue
            raise _error_http(e.code, cuerpo, destino) from None
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            ultimo = str(getattr(e, "reason", e))
            if intento < INTENTOS:
                time.sleep(PAUSA * intento)
    raise ErrorPublicar(f"No se pudo conectar con {destino}: {ultimo}. Revisa tu conexión y la dirección en Ajustes.")


class _ErrorHTTP(ErrorPublicar):
    def __init__(self, codigo: int, mensaje: str):
        super().__init__(mensaje)
        self.codigo = codigo


def _error_http(codigo: int, cuerpo: bytes, destino: str) -> _ErrorHTTP:
    """El mensaje del servicio, si lo dio; si no, uno propio según el código."""
    mensaje = ""
    try:
        error = json.loads(cuerpo).get("error")
        if isinstance(error, dict):
            mensaje = " ".join([str(error.get("mensaje") or ""), *map(str, error.get("detalles") or [])]).strip()
        elif isinstance(error, str):
            mensaje = error
    except (ValueError, AttributeError):
        pass
    if codigo == 401:
        mensaje = "El servicio rechazó la clave de publicador. Revísala en Ajustes."
    return _ErrorHTTP(codigo, mensaje or f"HTTP {codigo} de {destino}.")


def _servicio() -> _Servicio:
    cfg = config.cargar()
    if not cfg.puede_publicar:
        raise FaltaConfiguracion("Para publicar, escribe la dirección del servicio y tu clave de publicador en "
                                 "Ajustes de `mirame app` (o en las variables MIRAME_PUBLICAR_URL y "
                                 "MIRAME_PUBLICAR_CLAVE).")
    return _Servicio(cfg.publicar_url, cfg.publicar_clave)


def comprobar_configuracion() -> None:
    """Lanza `FaltaConfiguracion` si falta la dirección del servicio o la clave de publicador."""
    _servicio()


def probar(url: str, clave: str) -> str:
    """Comprueba que el servicio responde y que acepta la clave. Devuelve un mensaje para mostrar."""
    servicio = _Servicio(url, clave)
    salud = servicio.pedir("GET", RUTA_SALUD, con_clave=False)
    if salud.get("estado") != "ok":
        raise ErrorPublicar("Esa dirección respondió, pero no parece un servicio de Mírame Publica.")
    cuantas = len(servicio.pedir("GET", RUTA_API).get("publicaciones") or [])
    return f"Funciona: el servicio aceptó tu clave. Tienes {cuantas} {'publicación' if cuantas == 1 else 'publicaciones'}."


def limites() -> dict | None:
    """Lo que el servicio acepta: contraseña mínima, y cuánto pueden durar el enlace y cada acceso.

    None si el servicio es de una versión anterior, que no lo informa.
    """
    try:
        return _servicio().pedir("GET", RUTA_LIMITES)
    except _ErrorHTTP as e:
        if e.codigo == 404:
            return None
        raise


def duracion(horas: int) -> str:
    """«12 horas», «7 días»: una cantidad de horas, dicha como se dice."""
    if horas >= 48 and horas % 24 == 0:
        return f"{horas // 24} días"
    return "1 hora" if horas == 1 else f"{horas} horas"


def comprobar(lim: dict | None, contrasena: str | None = None, caduca_dias: int | None = None,
              sesion_horas: int | None = None) -> None:
    """Lanza `ErrorPublicar` si algo se pasa de lo que el servicio acepta. Así el aviso llega antes de subir nada."""
    if not lim:
        return
    if contrasena is not None and len(contrasena) < lim["contrasena_minima"]:
        raise ErrorPublicar(f"La contraseña debe tener al menos {lim['contrasena_minima']} caracteres.")
    if caduca_dias is not None and not 1 <= caduca_dias <= lim["caducidad_dias_maximo"]:
        raise ErrorPublicar(f"El enlace puede funcionar entre 1 y {lim['caducidad_dias_maximo']} días. "
                            f"Pediste {caduca_dias}.")
    if sesion_horas is not None and not 1 <= sesion_horas <= lim["sesion_horas_maximo"]:
        tope = lim["sesion_horas_maximo"]
        en_dias = f" ({duracion(tope)})" if duracion(tope).endswith("días") else ""
        raise ErrorPublicar(f"Cada acceso puede durar entre 1 y {tope} horas{en_dias}. Pediste {sesion_horas}.")


# ---------------------------------------------------------------- archivos
def _huella(ruta: Path) -> str:
    h = hashlib.sha256()
    with open(ruta, "rb") as f:
        while bloque := f.read(BLOQUE_HUELLA):
            h.update(bloque)
    return h.hexdigest()


def _archivos(carpeta: Path, temporal: Path) -> dict[str, Path]:
    """Lo que se sube: el video tal cual y una copia del reporte sin rutas de esta computadora."""
    video = carpeta / VIDEO
    if not video.exists() or not (carpeta / "resumen.json").exists():
        raise ErrorPublicar("Ese análisis no está completo: le falta el video o el resumen. Vuelve a analizarlo.")
    return {REPORTE: reporte.generar(carpeta, destino=temporal / REPORTE, para_publicar=True), VIDEO: video}


def _declarar(archivos: dict[str, Path]) -> list[dict]:
    return [{"nombre": nombre, "tamano": ruta.stat().st_size, "sha256": _huella(ruta)}
            for nombre, ruta in archivos.items()]


def _subir(servicio: _Servicio, publicacion: str, plan: dict, archivos: dict[str, Path], progreso: Progreso) -> None:
    """Sigue el plan: envía cada parte que falta a la dirección indicada. Si un enlace vence, pide el plan de nuevo."""
    progreso.etapa_nueva(ETAPA_SUBIR)
    total = sum(p["tamano"] for a in plan["archivos"] for p in a["partes"] if not p["recibida"])
    hecho = 0
    for vuelta in range(INTENTOS):
        pendiente = False
        for archivo in plan["archivos"]:
            ruta = archivos[archivo["nombre"]]
            with open(ruta, "rb") as f:
                for parte in archivo["partes"]:
                    if parte["recibida"]:
                        continue
                    progreso.revisar()
                    f.seek(parte["desde"])
                    pedido = urllib.request.Request(
                        parte["url"], data=f.read(parte["tamano"]), method=parte["metodo"],
                        headers={"User-Agent": AGENTE, "Content-Type": "application/octet-stream",
                                 **parte.get("cabeceras", {})})
                    try:
                        _enviar(pedido, ESPERA_PARTE, "el almacén de archivos")
                    except _ErrorHTTP as e:
                        if e.codigo in ENLACE_VENCIDO and vuelta < INTENTOS - 1:
                            pendiente = True
                            break
                        raise
                    parte["recibida"] = True
                    hecho += parte["tamano"]
                    progreso.aviso(f"{archivo['nombre']}: {hecho / 1e6:.0f} de {total / 1e6:.0f} MB",
                                   hecho / total if total else 1.0)
            if pendiente:
                break
        if not pendiente:
            return
        plan = servicio.pedir("GET", f"{RUTA_API}/{publicacion}/subidas/{plan['subida']}")


def _anotar(carpeta: Path, servicio: _Servicio, publicacion: dict, anterior: dict | None) -> dict:
    local = carpeta / REPORTE
    ahora = datetime.now().astimezone().isoformat(timespec="seconds")
    datos = {
        "servicio": servicio.url,
        "id": publicacion["id"],
        "enlace": publicacion["enlace"],
        "titulo": publicacion["titulo"],
        "publicado": (anterior or {}).get("publicado") or ahora,
        "actualizado": ahora,
        "caduca": publicacion["caduca"],
        "sesion_horas": publicacion["sesion_horas"],
        "archivos": {a["nombre"]: {"sha256": a["sha256"], "tamano": a["tamano"]} for a in publicacion["archivos"]},
        "reporte_modificado": local.stat().st_mtime if local.exists() else 0,
    }
    _guardar_estado(carpeta, datos)
    return datos


def _sincronizar(servicio: _Servicio, carpeta: Path, anterior: dict, progreso: Progreso) -> dict:
    """Sube lo que cambió y lo activa. Las partes que ya llegaron no se envían otra vez."""
    progreso.etapa_nueva(ETAPA_PREPARAR)
    with tempfile.TemporaryDirectory(prefix="mirame-publicar-") as temporal:
        archivos = _archivos(carpeta, Path(temporal))
        ruta = f"{RUTA_API}/{anterior['id']}"
        try:
            plan = servicio.pedir("POST", f"{ruta}/subidas", {"archivos": _declarar(archivos)})
        except _ErrorHTTP as e:
            if e.codigo == 404:
                raise NoPublicado("El servicio ya no tiene esta publicación: se retiró o caducó. "
                                  "Quítala con «Despublicar» y publícala de nuevo.") from None
            raise
        _subir(servicio, anterior["id"], plan, archivos, progreso)
        progreso.etapa_nueva(ETAPA_ACTIVAR)
        publicacion = servicio.pedir("POST", f"{ruta}/subidas/{plan['subida']}/confirmar")
    return _anotar(carpeta, servicio, publicacion, anterior)


# ---------------------------------------------------------------- operaciones
def publicar(carpeta: Path, contrasena: str, caduca_dias: int | None = None, sesion_horas: int | None = None,
             progreso: Progreso | None = None) -> dict:
    """Sube el análisis y devuelve su estado, con el enlace para compartir.

    Si una publicación anterior quedó a medias, la retoma: las partes que ya llegaron no se envían otra vez.
    """
    progreso = progreso or Progreso()
    servicio = _servicio()
    anterior = estado(carpeta)
    if anterior and not anterior.get("pendiente"):
        raise ErrorPublicar("Ese análisis ya está publicado. Para subir cambios, usa «Actualizar».")
    if anterior:   # quedó a medias: se retoma con la contraseña y los tiempos de ahora
        cambios = {"contrasena": contrasena, "caducidad_dias": caduca_dias, "sesion_horas": sesion_horas}
        try:
            servicio.pedir("PATCH", f"{RUTA_API}/{anterior['id']}", {k: v for k, v in cambios.items() if v is not None})
            return _sincronizar(servicio, carpeta, anterior, progreso)
        except (NoPublicado, _ErrorHTTP) as e:
            if isinstance(e, _ErrorHTTP) and e.codigo != 404:
                raise
            (carpeta / ARCHIVO_ESTADO).unlink(missing_ok=True)   # el servicio ya la limpió: se empieza de cero

    progreso.etapa_nueva(ETAPA_PREPARAR)
    with tempfile.TemporaryDirectory(prefix="mirame-publicar-") as temporal:
        archivos = _archivos(carpeta, Path(temporal))
        cuerpo = {"titulo": biblioteca.ficha(carpeta)["titulo"], "contrasena": contrasena,
                  "archivos": _declarar(archivos)}
        if caduca_dias is not None:
            cuerpo["caducidad_dias"] = caduca_dias
        if sesion_horas is not None:
            cuerpo["sesion_horas"] = sesion_horas
        creada = servicio.pedir("POST", RUTA_API, cuerpo)
        publicacion, plan = creada["publicacion"], creada["plan"]
        # Se anota de una vez: si la subida se corta, se puede retomar o retirar.
        _guardar_estado(carpeta, {"servicio": servicio.url, "id": publicacion["id"], "enlace": publicacion["enlace"],
                                  "pendiente": True})
        _subir(servicio, publicacion["id"], plan, archivos, progreso)
        progreso.etapa_nueva(ETAPA_ACTIVAR)
        publicacion = servicio.pedir("POST", f"{RUTA_API}/{publicacion['id']}/subidas/{plan['subida']}/confirmar")
    return _anotar(carpeta, servicio, publicacion, None)


def actualizar(carpeta: Path, contrasena: str | None = None, caduca_dias: int | None = None,
               sesion_horas: int | None = None, progreso: Progreso | None = None) -> dict:
    """Sube lo que cambió; el enlace no cambia. Opcionalmente cambia la contraseña o el tiempo de acceso."""
    progreso = progreso or Progreso()
    servicio = _servicio()
    anterior = estado(carpeta)
    if anterior is None or anterior.get("pendiente"):
        raise NoPublicado("Ese análisis no está publicado. Publícalo primero.")
    cambios = {"contrasena": contrasena, "caducidad_dias": caduca_dias, "sesion_horas": sesion_horas,
               "titulo": biblioteca.ficha(carpeta)["titulo"]}
    try:
        servicio.pedir("PATCH", f"{RUTA_API}/{anterior['id']}", {k: v for k, v in cambios.items() if v is not None})
    except _ErrorHTTP as e:
        if e.codigo == 404:
            raise NoPublicado("El servicio ya no tiene esta publicación: se retiró o caducó. "
                              "Quítala con «Despublicar» y publícala de nuevo.") from None
        raise
    return _sincronizar(servicio, carpeta, anterior, progreso)


def despublicar(carpeta: Path) -> None:
    """Retira la publicación: el enlace deja de funcionar. El análisis local no se toca."""
    anterior = estado(carpeta)
    if anterior is None:
        raise NoPublicado("Ese análisis no está publicado.")
    try:
        _servicio().pedir("DELETE", f"{RUTA_API}/{anterior['id']}")
    except _ErrorHTTP as e:
        if e.codigo != 404:   # 404: el servicio ya no la tenía
            raise
    (carpeta / ARCHIVO_ESTADO).unlink(missing_ok=True)
