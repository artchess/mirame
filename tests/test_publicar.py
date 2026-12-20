"""Publicar, actualizar y despublicar, contra un servicio de mentira que habla la misma API.

El servicio real es un proyecto aparte, `mirame-publica`, con sus propias pruebas. Aquí se prueba
el lado de la app: qué pide, qué sube, qué anota y qué muestra.
"""

import hashlib
import json
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np
import pandas as pd
import pytest

from mirame import analisis, biblioteca, cli, config, publicar, reporte, rutas
from mirame.analisis import Parametros
from mirame.web import servidor


def pedir(url, metodo="GET", cuerpo=None, cabeceras=None):
    datos = json.dumps(cuerpo).encode() if cuerpo is not None else None
    req = urllib.request.Request(url, data=datos, method=metodo,
                                 headers={"Content-Type": "application/json", **(cabeceras or {})})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, r.read(), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read(), dict(e.headers)


CLAVE = "mp_abc123_secreto-de-prueba"
CONTRASENA = "contraseña-de-prueba"
PARTE = 1 << 20   # bytes por parte: el reporte cabe en una y el video de prueba ocupa cuatro


class ServicioFalso:
    """En memoria: una publicación, sus partes y lo que quedó vigente."""

    def __init__(self):
        self.publicaciones: dict[str, dict] = {}
        self.partes: dict[str, bytes] = {}        # "<sha>/<numero>" → bytes
        self.pedidos: list[tuple[str, str, dict | None]] = []
        self.fallar_parte: int | None = None      # número de petición de parte que responde 500 siempre
        self.vencer_partes = 0                    # cuántas veces responder 403 (enlace vencido)
        self.subidas_de_partes = 0
        self.url = ""
        self.limites: dict | None = {   # None: un servicio anterior, que no informa sus límites
            "contrasena_minima": 8, "caducidad_dias": 90, "caducidad_dias_maximo": 365,
            "sesion_horas": 8, "sesion_horas_maximo": 168, "max_mb_por_publicacion": 600, "max_publicaciones": 50,
            "archivos_obligatorios": ["reporte.html", "video.mp4"], "archivos_permitidos": ["reporte.html", "video.mp4"]}

    def plan(self, pub: dict, archivos: list[dict]) -> dict:
        pub["subidas"] += 1
        pub["declarados"] = archivos
        vigentes = {a["nombre"]: a["sha256"] for a in pub["archivos"]}
        por_subir = [a for a in archivos if vigentes.get(a["nombre"]) != a["sha256"]]
        return {
            "subida": f"s{pub['subidas']}", "vence": "2030-01-01T00:00:00Z",
            "conservados": [a["nombre"] for a in archivos if a not in por_subir],
            "archivos": [{**a, "partes": [
                {"numero": n + 1, "desde": desde, "tamano": min(PARTE, a["tamano"] - desde),
                 "recibida": f"{a['sha256']}/{n + 1}" in self.partes, "metodo": "PUT",
                 "url": f"{self.url}/almacen/{a['sha256']}/{n + 1}", "cabeceras": {"x-prueba": "1"}}
                for n, desde in enumerate(range(0, a["tamano"], PARTE))]} for a in por_subir],
        }

    def vista(self, pub: dict) -> dict:
        return {k: pub[k] for k in ("id", "titulo", "enlace", "caduca", "sesion_horas", "archivos")}


@pytest.fixture()
def servicio():
    falso = ServicioFalso()

    class Manejador(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _responder(self, codigo, cuerpo=None):
            datos = json.dumps(cuerpo).encode() if cuerpo is not None else b""
            self.send_response(codigo)
            self.send_header("Content-Length", str(len(datos)))
            self.end_headers()
            self.wfile.write(datos)

        def _atender(self):
            n = int(self.headers.get("Content-Length") or 0)
            crudo = self.rfile.read(n) if n else b""
            p = self.path.strip("/").split("/")
            if p[0] == "almacen":                 # una parte: va sin la clave de publicador
                assert "Authorization" not in self.headers and self.headers["x-prueba"] == "1"
                falso.subidas_de_partes += 1
                if falso.vencer_partes:
                    falso.vencer_partes -= 1
                    return self._responder(403, {"error": "enlace vencido"})
                if falso.fallar_parte == falso.subidas_de_partes:
                    falso.fallar_parte += 1       # sigue fallando en cada reintento
                    return self._responder(500)
                falso.partes[f"{p[1]}/{p[2]}"] = crudo
                return self._responder(201)
            if self.path == "/salud":
                return self._responder(200, {"estado": "ok"})
            if self.headers.get("Authorization") != f"Bearer {CLAVE}":
                return self._responder(401, {"error": {"codigo": "no_autorizado", "mensaje": "no"}})
            cuerpo = json.loads(crudo) if crudo else None
            if self.path == "/api/v1/limites":
                return self._responder(200, falso.limites) if falso.limites else self._responder(404)
            falso.pedidos.append((self.command, self.path, cuerpo))
            resto = p[3:]                          # después de api/v1/publicaciones
            if not resto and self.command == "GET":
                return self._responder(200, {"publicaciones": [falso.vista(x) for x in falso.publicaciones.values()]})
            if not resto and self.command == "POST":
                if len(cuerpo["contrasena"]) < 8:
                    return self._responder(422, {"error": {"codigo": "datos_invalidos",
                                                           "mensaje": "La contraseña debe tener al menos 8 caracteres."}})
                id_ = f"pub{len(falso.publicaciones) + 1}"
                pub = {"id": id_, "titulo": cuerpo["titulo"], "enlace": f"{falso.url}/p/{id_}", "archivos": [],
                       "caduca": "2027-02-25T18:00:00Z", "sesion_horas": cuerpo.get("sesion_horas") or 8,
                       "contrasena": cuerpo["contrasena"], "subidas": 0}
                falso.publicaciones[id_] = pub
                return self._responder(201, {"publicacion": falso.vista(pub), "plan": falso.plan(pub, cuerpo["archivos"])})
            pub = falso.publicaciones.get(resto[0])
            if pub is None:
                return self._responder(404, {"error": {"codigo": "no_encontrado", "mensaje": "No existe."}})
            if len(resto) == 1 and self.command == "PATCH":
                pub.update({k: v for k, v in cuerpo.items() if k in ("titulo", "contrasena", "sesion_horas")})
                return self._responder(200, falso.vista(pub))
            if len(resto) == 1 and self.command == "DELETE":
                del falso.publicaciones[resto[0]]
                return self._responder(204)
            if resto[1:] == ["subidas"] and self.command == "POST":
                return self._responder(201, falso.plan(pub, cuerpo["archivos"]))
            if len(resto) == 3 and self.command == "GET":
                pub["subidas"] -= 1
                return self._responder(200, falso.plan(pub, pub["declarados"]))
            if resto[-1] == "confirmar":
                for a in pub["declarados"]:
                    partes = [falso.partes.get(f"{a['sha256']}/{n + 1}") for n in range(-(-a["tamano"] // PARTE))]
                    vigente = any(v["sha256"] == a["sha256"] for v in pub["archivos"])
                    if not vigente and (None in partes or hashlib.sha256(b"".join(partes)).hexdigest() != a["sha256"]):
                        return self._responder(409, {"error": {"codigo": "subida_incompleta", "mensaje": "Faltan partes."}})
                pub["archivos"] = pub["declarados"]
                return self._responder(200, falso.vista(pub))
            return self._responder(404)

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _atender

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Manejador)
    falso.url = f"http://127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield falso
    srv.shutdown()


@pytest.fixture(autouse=True)
def sin_pausas(monkeypatch):
    monkeypatch.setattr(publicar, "PAUSA", 0)


@pytest.fixture()
def carpeta(monkeypatch):
    """Un análisis completo y pequeño, cuyo video vino de un archivo local."""
    c = rutas.analisis() / "2026-01-01_prueba"
    c.mkdir()
    n = 40
    df = pd.DataFrame({"t": np.round(np.arange(n) / 4, 3), "rostro": [True] * n, "pitch": [0.0] * n,
                       "ojos": [0.1] * n, "ancho_rostro": [100] * n,
                       "x": [0.4] * n, "y": [0.3] * n, "w": [0.1] * n, "h": [0.2] * n})
    analisis.guardar(c, df, Parametros(), {"titulo": "Sermón de prueba", "duracion_analizada": 10.0,
                                           "origen": "/Users/ana/Videos/Sermón del domingo.mp4"})
    (c / "video.mp4").write_bytes(bytes(range(256)) * 14 * 1024)     # 3,5 MB: cuatro partes
    reporte.generar(c)
    return c


@pytest.fixture()
def configurado(servicio):
    config.guardar({"publicar_url": servicio.url + "/", "publicar_clave": CLAVE})
    return servicio


# ---------------------------------------------------------------- configuración
def test_sin_configurar_no_se_publica_nada(carpeta):
    assert not config.cargar().puede_publicar and config.cargar().publica()["puede_publicar"] is False
    with pytest.raises(publicar.FaltaConfiguracion, match="MIRAME_PUBLICAR_URL"):
        publicar.publicar(carpeta, CONTRASENA)
    assert publicar.estado(carpeta) is None and biblioteca.ficha(carpeta)["publicacion"] is None


def test_la_clave_de_publicador_se_guarda_y_se_muestra_enmascarada(servicio, monkeypatch):
    c = config.guardar({"publicar_url": servicio.url + "/", "publicar_clave": CLAVE})
    assert c.publicar_url == servicio.url and c.puede_publicar          # sin la barra final
    assert c.publica()["publicar_clave"] == "mp_a…ueba" and CLAVE not in json.dumps(c.publica())
    assert config.guardar({"publicar_clave": "mp_a…ueba"}).publicar_clave == CLAVE   # enmascarada: no se cambió
    monkeypatch.setenv("MIRAME_PUBLICAR_CLAVE", "mp_del_entorno")
    assert config.cargar().publicar_clave == "mp_del_entorno"
    assert "publicar_clave" in config.cargar().publica()["desde_entorno"]


# ---------------------------------------------------------------- reporte para publicar
def test_la_copia_para_publicar_no_lleva_rutas_de_la_computadora(carpeta, tmp_path):
    local = (carpeta / "reporte.html").read_text()
    assert str(carpeta) in local and "/Users/ana/Videos" in local
    antes = (carpeta / "reporte.html").stat().st_mtime_ns

    copia = reporte.generar(carpeta, destino=tmp_path / "copia.html", para_publicar=True).read_text()

    assert str(carpeta.parent) not in copia and "/Users/ana" not in copia
    assert '"carpeta":"2026-01-01_prueba"' in copia and '"origen":"Sermón del domingo.mp4"' in copia
    assert (carpeta / "reporte.html").stat().st_mtime_ns == antes       # el reporte local no se tocó
    # Un enlace de YouTube no es una ruta local: se conserva. Una ruta de Windows también se reduce.
    assert reporte._sin_rutas({"video": {"origen": "https://youtu.be/abc"}})["video"]["origen"] == "https://youtu.be/abc"
    assert reporte._sin_rutas({"video": {"origen": r"C:\Users\ana\sermon.mp4"}})["video"]["origen"] == "sermon.mp4"


# ---------------------------------------------------------------- publicar
def test_publicar_sube_reporte_y_video_y_anota_el_enlace(carpeta, configurado):
    datos = publicar.publicar(carpeta, CONTRASENA, caduca_dias=30, sesion_horas=4)

    pub = configurado.publicaciones["pub1"]
    metodo, ruta, cuerpo = configurado.pedidos[0]
    assert (metodo, ruta) == ("POST", "/api/v1/publicaciones")
    assert cuerpo["titulo"] == "Sermón de prueba" and cuerpo["caducidad_dias"] == 30 and cuerpo["sesion_horas"] == 4
    assert [a["nombre"] for a in cuerpo["archivos"]] == ["reporte.html", "video.mp4"]
    assert {a["nombre"] for a in pub["archivos"]} == {"reporte.html", "video.mp4"}
    video = next(a for a in pub["archivos"] if a["nombre"] == "video.mp4")
    assert b"".join(configurado.partes[f"{video['sha256']}/{n}"] for n in range(1, 5)) == (carpeta / "video.mp4").read_bytes()
    subido = next(a for a in pub["archivos"] if a["nombre"] == "reporte.html")
    assert b"/Users/ana" not in configurado.partes[f"{subido['sha256']}/1"]     # se subió la copia sin rutas

    assert datos["enlace"] == f"{configurado.url}/p/pub1" and datos["sesion_horas"] == 4
    guardado = (carpeta / "publicacion.json").read_text()
    assert json.loads(guardado)["id"] == "pub1" and "pendiente" not in json.loads(guardado)
    assert CONTRASENA not in guardado and CLAVE not in guardado               # ni la contraseña ni la clave
    assert CONTRASENA not in datos["enlace"]
    ficha = biblioteca.ficha(carpeta)["publicacion"]
    assert ficha["enlace"] == datos["enlace"] and ficha["con_cambios"] is False and ficha["pendiente"] is False


def test_publicar_dos_veces_pide_actualizar(carpeta, configurado):
    publicar.publicar(carpeta, CONTRASENA)
    with pytest.raises(publicar.ErrorPublicar, match="ya está publicado"):
        publicar.publicar(carpeta, CONTRASENA)
    assert len(configurado.publicaciones) == 1


def test_el_servicio_explica_por_que_rechaza(carpeta, configurado):
    with pytest.raises(publicar.ErrorPublicar, match="al menos 8 caracteres"):
        publicar.publicar(carpeta, "corta")
    assert publicar.estado(carpeta) is None

    config.guardar({"publicar_clave": "mp_otra_clave-que-no-existe"})
    with pytest.raises(publicar.ErrorPublicar, match="rechazó la clave de publicador"):
        publicar.publicar(carpeta, CONTRASENA)

    config.guardar({"publicar_url": "http://127.0.0.1:9"})     # nadie escucha ahí
    monkeypatch_intentos = publicar.INTENTOS
    publicar.INTENTOS = 1
    try:
        with pytest.raises(publicar.ErrorPublicar, match="No se pudo conectar"):
            publicar.publicar(carpeta, CONTRASENA)
    finally:
        publicar.INTENTOS = monkeypatch_intentos


def test_un_analisis_sin_video_no_se_publica(carpeta, configurado):
    (carpeta / "video.mp4").unlink()
    with pytest.raises(publicar.ErrorPublicar, match="no está completo"):
        publicar.publicar(carpeta, CONTRASENA)
    assert configurado.pedidos == []


def test_una_subida_cortada_se_retoma_sin_repetir_lo_que_llego(carpeta, configurado):
    configurado.fallar_parte = 3     # la tercera parte falla en todos sus intentos
    with pytest.raises(publicar.ErrorPublicar, match="HTTP 500"):
        publicar.publicar(carpeta, CONTRASENA)
    assert publicar.estado(carpeta)["pendiente"] is True
    assert biblioteca.ficha(carpeta)["publicacion"]["pendiente"] is True
    llegaron = len(configurado.partes)
    assert llegaron == 2

    configurado.fallar_parte = None
    antes = configurado.subidas_de_partes
    datos = publicar.publicar(carpeta, "otra-contraseña")     # se retoma, con la contraseña de ahora

    assert configurado.subidas_de_partes - antes == 5 - llegaron      # solo las que faltaban
    assert len(configurado.publicaciones) == 1 and configurado.publicaciones["pub1"]["contrasena"] == "otra-contraseña"
    assert "pendiente" not in publicar.estado(carpeta) and datos["enlace"].endswith("/p/pub1")


def test_si_un_enlace_de_subida_vence_se_pide_el_plan_de_nuevo(carpeta, configurado):
    configurado.vencer_partes = 1
    publicar.publicar(carpeta, CONTRASENA)
    assert any(m == "GET" and "/subidas/" in r for m, r, _ in configurado.pedidos)
    assert len(configurado.publicaciones["pub1"]["archivos"]) == 2


# ---------------------------------------------------------------- actualizar y despublicar
def test_actualizar_sube_solo_lo_que_cambio(carpeta, configurado):
    primero = publicar.publicar(carpeta, CONTRASENA)
    antes = configurado.subidas_de_partes

    publicar.actualizar(carpeta)
    assert configurado.subidas_de_partes == antes, "sin cambios, no sube nada"

    resumen = json.loads((carpeta / "resumen.json").read_text())
    resumen["video"]["titulo"] = "Sermón corregido"
    (carpeta / "resumen.json").write_text(json.dumps(resumen))
    time.sleep(0.01)
    reporte.generar(carpeta)
    assert biblioteca.ficha(carpeta)["publicacion"]["con_cambios"] is True

    datos = publicar.actualizar(carpeta, contrasena="contraseña-nueva", sesion_horas=2)

    assert configurado.subidas_de_partes == antes + 1, "solo el reporte: el video no cambió"
    pub = configurado.publicaciones["pub1"]
    assert (pub["titulo"], pub["contrasena"], pub["sesion_horas"]) == ("Sermón corregido", "contraseña-nueva", 2)
    assert datos["enlace"] == primero["enlace"] and datos["publicado"] == primero["publicado"]
    assert biblioteca.ficha(carpeta)["publicacion"]["con_cambios"] is False


def test_actualizar_algo_no_publicado_o_que_el_servicio_ya_no_tiene(carpeta, configurado):
    with pytest.raises(publicar.NoPublicado, match="no está publicado"):
        publicar.actualizar(carpeta)
    publicar.publicar(carpeta, CONTRASENA)
    configurado.publicaciones.clear()      # caducó y el servicio la limpió
    with pytest.raises(publicar.NoPublicado, match="ya no tiene esta publicación"):
        publicar.actualizar(carpeta)


def test_despublicar_retira_y_olvida(carpeta, configurado):
    with pytest.raises(publicar.NoPublicado):
        publicar.despublicar(carpeta)
    publicar.publicar(carpeta, CONTRASENA)

    publicar.despublicar(carpeta)

    assert configurado.publicaciones == {} and not (carpeta / "publicacion.json").exists()
    assert (carpeta / "video.mp4").exists() and (carpeta / "reporte.html").exists()      # lo local no se toca
    # Si el servicio ya no la tenía, igual se olvida aquí.
    publicar.publicar(carpeta, CONTRASENA)
    configurado.publicaciones.clear()
    publicar.despublicar(carpeta)
    assert publicar.estado(carpeta) is None


def test_probar_la_configuracion(configurado, carpeta):
    assert "0 publicaciones" in publicar.probar(configurado.url, CLAVE)
    publicar.publicar(carpeta, CONTRASENA)
    assert "1 publicación." in publicar.probar(configurado.url, CLAVE)
    with pytest.raises(publicar.ErrorPublicar, match="rechazó la clave"):
        publicar.probar(configurado.url, "mp_mala_clave")


# ---------------------------------------------------------------- línea de comandos
def test_comandos_publicar_actualizar_y_despublicar(carpeta, configurado, monkeypatch, capsys):
    import io

    monkeypatch.setattr("sys.stdin", io.StringIO(CONTRASENA + "\n"))
    cli.main(["publicar", carpeta.name, "--caduca", "15"])
    salida = capsys.readouterr().out
    assert f"{configurado.url}/p/pub1" in salida and "25/02/2027" in salida and CONTRASENA not in salida
    assert configurado.publicaciones["pub1"]["contrasena"] == CONTRASENA

    cli.main(["actualizar", carpeta.name])
    assert "Actualizado" in capsys.readouterr().out

    with pytest.raises(SystemExit, match="está publicado"):
        cli.main(["borrar", carpeta.name, "--si"])
    assert carpeta.exists()

    cli.main(["despublicar", carpeta.name, "--si"])
    assert "Publicación retirada" in capsys.readouterr().out and configurado.publicaciones == {}
    with pytest.raises(SystemExit, match="no está publicado"):
        cli.main(["despublicar", carpeta.name, "--si"])


def test_el_comando_avisa_si_falta_configurar(carpeta):
    with pytest.raises(SystemExit, match="MIRAME_PUBLICAR_URL"):
        cli.main(["publicar", carpeta.name])


# ---------------------------------------------------------------- la app
@pytest.fixture()
def base():
    app = servidor.App()
    srv = servidor._escuchar(18730, lambda p: servidor.crear_manejador(app, p))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def _esperar(base, estado="listo"):
    for _ in range(200):
        trabajos = json.loads(pedir(base + "/api/trabajos")[1])
        if trabajos and trabajos[0]["estado"] not in ("en_cola", "corriendo"):
            assert trabajos[0]["estado"] == estado, trabajos[0]
            return trabajos[0]
        time.sleep(0.05)
    raise AssertionError("el trabajo no terminó")


def test_la_app_publica_actualiza_y_despublica(base, carpeta, servicio):
    ruta = f"{base}/api/analisis/{carpeta.name}"
    codigo, cuerpo, _ = pedir(f"{ruta}/publicar", "POST", {"contrasena": CONTRASENA})
    assert codigo == 400 and "Ajustes" in json.loads(cuerpo)["error"]         # falta configurar

    codigo, cuerpo, _ = pedir(base + "/api/ajustes", "POST", {"publicar_url": servicio.url, "publicar_clave": CLAVE})
    assert json.loads(cuerpo)["puede_publicar"] is True and CLAVE not in cuerpo.decode()
    prueba = json.loads(pedir(base + "/api/ajustes/probar", "POST", {"tipo": "publicar", "publicar_url": servicio.url,
                                                                    "publicar_clave": "mp_a…ueba"})[1])
    assert prueba["ok"] is True and "aceptó tu clave" in prueba["mensaje"]     # enmascarada: usa la guardada
    mala = json.loads(pedir(base + "/api/ajustes/probar", "POST", {"tipo": "publicar", "publicar_url": servicio.url,
                                                                  "publicar_clave": "mp_mala_clave"})[1])
    assert mala["ok"] is False

    assert pedir(f"{ruta}/publicar", "POST", {})[0] == 400                    # sin contraseña
    assert pedir(f"{ruta}/publicar", "POST", {"contrasena": CONTRASENA, "caduca_dias": "pronto"})[0] == 400
    assert pedir(f"{ruta}/actualizar", "POST", {})[0] == 400                  # todavía no está publicado

    codigo, cuerpo, _ = pedir(f"{ruta}/publicar", "POST", {"contrasena": CONTRASENA, "caduca_dias": "30", "sesion_horas": ""})
    trabajo = json.loads(cuerpo)
    assert codigo == 200 and trabajo["tipo"] == "publicar" and CONTRASENA not in cuerpo.decode()
    terminado = _esperar(base)
    assert terminado["plan"] == ["Preparando la publicación", "Subiendo el análisis", "Activando el enlace"]
    ficha = next(a for a in json.loads(pedir(base + "/api/analisis")[1]) if a["id"] == carpeta.name)
    assert ficha["publicacion"]["enlace"] == f"{servicio.url}/p/pub1"

    codigo, cuerpo, _ = pedir(ruta, "DELETE")
    assert codigo == 409 and "despublícalo" in json.loads(cuerpo)["error"]     # publicado: no se borra sin retirar

    assert json.loads(pedir(f"{ruta}/actualizar", "POST", {"sesion_horas": 3})[1])["tipo"] == "actualizar"
    time.sleep(0.2)
    _esperar(base)
    assert servicio.publicaciones["pub1"]["sesion_horas"] == 3

    assert json.loads(pedir(f"{ruta}/despublicar", "POST")[1]) == {"ok": True}
    assert servicio.publicaciones == {}
    assert pedir(ruta, "DELETE")[0] == 200


def test_la_app_avisa_de_inmediato_si_algo_se_pasa_del_limite(base, carpeta, configurado):
    """El aviso llega en la respuesta, para mostrarlo en el mismo diálogo: no se encola ningún trabajo."""
    ruta = f"{base}/api/analisis/{carpeta.name}"
    limites = json.loads(pedir(base + "/api/publicar/limites")[1])
    assert (limites["sesion_horas_maximo"], limites["caducidad_dias_maximo"], limites["contrasena_minima"]) == (168, 365, 8)

    def rechazo(cuerpo, accion="publicar"):
        codigo, respuesta, _ = pedir(f"{ruta}/{accion}", "POST", cuerpo)
        assert codigo == 400
        return json.loads(respuesta)["error"]

    assert rechazo({"contrasena": CONTRASENA, "sesion_horas": 200}) == \
        "Cada acceso puede durar entre 1 y 168 horas (7 días). Pediste 200."
    assert rechazo({"contrasena": CONTRASENA, "caduca_dias": 400}) == "El enlace puede funcionar entre 1 y 365 días. Pediste 400."
    assert rechazo({"contrasena": CONTRASENA, "sesion_horas": 0}).startswith("Cada acceso puede durar entre 1 y 168")
    assert rechazo({"contrasena": "corta"}) == "La contraseña debe tener al menos 8 caracteres."
    assert json.loads(pedir(base + "/api/trabajos")[1]) == [] and configurado.publicaciones == {}

    # En el tope justo, sí: 168 horas.
    assert pedir(f"{ruta}/publicar", "POST", {"contrasena": CONTRASENA, "sesion_horas": 168})[0] == 200
    _esperar(base)
    ficha = next(a for a in json.loads(pedir(base + "/api/analisis")[1]) if a["id"] == carpeta.name)
    assert ficha["publicacion"]["sesion_horas"] == 168
    # Al actualizar, lo mismo; y lo que no se cambia, no se comprueba.
    assert rechazo({"sesion_horas": 169}, "actualizar").endswith("Pediste 169.")
    assert rechazo({"contrasena": "corta"}, "actualizar") == "La contraseña debe tener al menos 8 caracteres."
    assert len(json.loads(pedir(base + "/api/trabajos")[1])) == 1


def test_con_un_servicio_que_no_informa_limites_el_error_queda_en_el_trabajo(base, carpeta, configurado):
    configurado.limites = None
    assert json.loads(pedir(base + "/api/publicar/limites")[1]) == {}
    pedir(f"{base}/api/analisis/{carpeta.name}/publicar", "POST", {"contrasena": "corta"})
    assert "al menos 8 caracteres" in _esperar(base, "error")["error"]


def test_duraciones_dichas_como_se_dicen():
    assert [publicar.duracion(h) for h in (1, 8, 24, 36, 48, 168)] == ["1 hora", "8 horas", "24 horas", "36 horas", "2 días", "7 días"]
    publicar.comprobar(None, contrasena="x", sesion_horas=9999)   # sin límites conocidos, decide el servicio
