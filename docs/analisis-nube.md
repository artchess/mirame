# Análisis: llevar Mírame a la nube

Este documento analiza qué haría falta para ofrecer Mírame como servicio en la nube, primero en Azure Container Apps y después quizá en AWS, sin dejar de instalarse en Windows y macOS como hoy.

Es un análisis, no un plan aprobado. Lo que dice sobre el código se revisó en la versión 0.5.1 del fork. Lo que dice sobre Azure, yt-dlp y YouTube sale de su documentación oficial, consultada el 24 de noviembre de 2026; las fuentes están al final. Lo que no se pudo verificar está marcado.

## En corto

- **Sí se puede montar en Azure Container Apps**, pero no tal como está: hoy es una app de un solo usuario que solo escucha en la propia computadora.
- **La descarga de YouTube es el punto más frágil.** Desde un servidor conviene que la vía principal sea subir el video, y dejar YouTube apagado o como intento sin garantía.
- **Publicar reportes desde la app de escritorio** (opción C, sección 5) es el camino preferido. Primera etapa: enlace y contraseña por publicación, sin Keycloak ni base de datos. Etapa posterior: invitados que cada usuario añade o quita, con Keycloak.
- **Donde haya cuentas, la autenticación será con Keycloak** (sección 7): no depende de la nube, reúne varios proveedores de inicio de sesión y administra usuarios, roles y grupos en un solo lugar.
- **La base de datos con Alembic será opcional** (sección 8), también en la nube. Sin ella los datos de cada usuario se separan por carpeta; con ella hay un índice, y más adelante espacios de trabajo compartidos.
- **Los archivos irán a un almacén intercambiable** (sección 9): Azure Storage en la nube y la carpeta local de siempre en la instalación de escritorio, con la misma interfaz.
- **Se puede hacer sin tocar casi nada del núcleo**, con módulos opcionales que se encienden por variables de entorno (sección 3). Con todo apagado, la app es la de hoy.
- **Hay caminos más ligeros** que conviene pesar antes (sección 4): compartir la carpeta del análisis, usar una sola computadora del grupo con acceso privado, o analizar en local y usar la nube solo para compartir los reportes.

## 1. Cómo está hecha hoy

| Aspecto | Hoy | Qué implica en la nube |
|---|---|---|
| Servidor | `http.server` de la biblioteca estándar; escucha solo en `127.0.0.1` y rechaza cualquier otro `Host` u `Origin` | Hay que permitir otra dirección y otro dominio. No es un servidor pensado para internet |
| Usuarios | No hay. Quien abre la página es el dueño | Falta autenticación y separar los datos de cada persona |
| Datos | Una carpeta (`~/Mirame` o `MIRAME_DATOS`) con una subcarpeta por análisis | Falta una carpeta por usuario, o metadatos en una base de datos |
| Claves de IA | Un archivo `configuracion.json`; cualquiera que abra Ajustes las cambia | En la nube cada usuario pondrá las suyas, cifradas en la base de datos (sección 8) |
| Trabajos | Una cola en memoria, de uno en uno, en un hilo del mismo proceso | Si el contenedor se reinicia o se apaga, el trabajo se pierde |
| Origen del video | Enlace de YouTube, o una ruta de archivo del propio servidor | Aceptar rutas del servidor es un riesgo: hay que cerrarlo |
| Subida de video | `POST /api/subir` recibe el archivo entero en una sola petición | Una subida larga puede pasar del límite de tiempo de la plataforma |
| Proceso | CPU: MediaPipe y ffmpeg. No usa GPU | Necesita varios núcleos durante minutos. Falta medirlo en un servidor |
| Modelo de MediaPipe | Se descarga de internet la primera vez | Conviene dejarlo dentro de la imagen |
| ffmpeg y Deno | Llegan como paquetes de Python | Ayuda: la imagen no necesita instalarlos aparte |
| Reporte | Un HTML con todo incluido; el video se sirve aparte, con peticiones por rangos | Sirve igual, pero el video debe salir de un almacenamiento protegido |
| Capturas PNG | Opcionales, con Playwright y Chromium | Engordan mucho la imagen. Se pueden dejar fuera |

Cada análisis ocupa entre 160 y 275 MB, casi todo por el video recortado. La caché de descargas pesa aparte: 1,5 GB con ocho videos.

## 2. La descarga de YouTube

### Lo que dice la documentación de yt-dlp

- **Bloqueo por uso.** Un error 429 o 402 significa que el servicio «está bloqueando tu dirección IP por exceso de uso».
- **Límites.** Una sesión sin cuenta alcanza unas 300 descargas por hora; con cuenta, unas 2000. Recomienda esperar de 5 a 10 segundos entre descargas.
- **Cuentas.** «Al usar tu cuenta con yt-dlp, corres el riesgo de que sea suspendida, temporal o permanentemente». Las cookies además se renuevan seguido.
- **Tokens de origen.** YouTube los exige cada vez más. yt-dlp no puede generarlos: hay que darlos desde fuera, con un complemento que no es del proyecto.
- **Mantenimiento.** Necesita un motor de JavaScript (Deno). La versión estable «queda vieja» y recomiendan la de cada noche. YouTube cambia seguido.

La documentación oficial no habla de direcciones de centros de datos. Varias guías de terceros, algunas de vendedores de proxies, coinciden en que el aviso «Sign in to confirm you're not a bot» aparece sobre todo desde rangos de Azure, AWS o Google Cloud. No se verificó desde Azure.

### Lo que dicen los términos de YouTube

Los Términos del Servicio (vigentes desde el 5 de enero de 2022) no permiten descargar el contenido sin autorización de YouTube y de los titulares, ni acceder al servicio «con cualquier medio automatizado», ni eludir lo que restringe la copia. Las políticas para desarrolladores de la API tampoco permiten guardar copias del contenido audiovisual sin aprobación previa.

En una computadora personal eso es decisión de cada usuario. En un servicio, quien descarga es el servicio.

### Recomendación

| Opción | Qué implica | Recomendación |
|---|---|---|
| Subir el video | El usuario sube su archivo. No depende de YouTube | **Vía principal en la nube** |
| YouTube sin garantía | Se intenta, y si YouTube lo niega se pide subir el archivo | Aceptable para un grupo pequeño, apagado por defecto |
| Proxies residenciales | Costo mensual, calidad variable y el mismo problema de términos | No |
| Cookies de una cuenta | Riesgo de que suspendan la cuenta | No |
| Analizar desde una conexión de casa | La descarga sale de la computadora del usuario o del grupo | Ver las alternativas 2 y 5 de la sección 4 |

La app ya tiene «Elegir un video de tu computadora». En la nube solo hay que hacerla la opción por defecto y resolver las subidas grandes.

## 3. Dos condiciones de diseño

**Que no dependa de una nube.** Se logra usando solo piezas con equivalente en cualquier proveedor:

- Contenedores comunes, sin funciones propias de Azure Container Apps.
- OpenID Connect para la autenticación.
- PostgreSQL como base de datos.
- Un almacén de archivos detrás de una interfaz pequeña, con una implementación por proveedor.
- La configuración por variables de entorno.
- La infraestructura descrita con Terraform u OpenTofu, no con Bicep.

**Que no invada la app local.** Se logra así:

- **Una capa aparte.** Todo lo de la nube vive en un módulo propio (por ejemplo `mirame.nube`) y en dependencias opcionales (`mirame[nube]`). La instalación local no las carga.
- **El núcleo no cambia.** `proceso.py`, `analisis.py`, `lecturas.py` y `estructura.py` siguen trabajando sobre una carpeta. La capa de la nube decide qué carpeta.
- **Costuras mínimas.** El único cambio previsible en el núcleo es que `rutas.py` acepte una carpeta de datos por petición, además de la variable `MIRAME_DATOS`.
- **Sin base de datos en local.** La app de escritorio sigue siendo archivos.

Esto respeta las decisiones del proyecto original: instalar es un comando, sin dependencias para la web y todo funciona sin claves.

### Módulos que se encienden por configuración

Cada pieza de la nube es un módulo opcional. La propuesta es encenderlos con variables de entorno, que es como Mírame ya recibe las claves de IA y la carpeta de datos, y es lo que cualquier plataforma de contenedores sabe inyectar. Los nombres son una propuesta:

| Módulo | Variable | Valores | Sin definir |
|---|---|---|---|
| Autenticación | `MIRAME_AUTENTICACION` | `oidc` (con la dirección del emisor y el cliente en otras variables) | Sin inicio de sesión, como hoy |
| Almacén de archivos | `MIRAME_ALMACEN` | `local`, `azure` y, más adelante, `s3` | `local`: la carpeta de datos |
| Base de datos | `MIRAME_BASE_DATOS` | La dirección de PostgreSQL | Sin base de datos: solo archivos |
| Descarga de YouTube | `MIRAME_YOUTUBE` | `0` para apagarla | Encendida, como hoy |
| Publicar (escritorio) | `MIRAME_PUBLICAR` | La dirección del servicio de publicaciones | Sin botón de publicar, como hoy |
| Claves de IA | `MIRAME_CLAVES` | `usuario`: cada quien las suyas, cifradas en la base de datos. `servicio`: las del despliegue, por variables de entorno | Las del archivo local, como hoy |

Ya existen y siguen igual: `MIRAME_DATOS`, `GROQ_API_KEY`, `OPENAI_API_KEY`, `MIRAME_API` y las demás claves.

Combinaciones previstas:

| Despliegue | Autenticación | Almacén | Base de datos |
|---|---|---|---|
| Escritorio (Windows o macOS) | Apagada | `local` | Apagada |
| Nube mínima | `oidc` con Keycloak | `local` sobre un volumen, o `azure` | Apagada |
| Nube completa | `oidc` con Keycloak | `azure` | Encendida |

Dos reglas mantienen esto manejable:

- **Con todo sin definir, la app se comporta exactamente como hoy.** Así la instalación de escritorio no cambia ni carga dependencias nuevas.
- **Cada módulo trae sus dependencias como un extra aparte** (por ejemplo `mirame[nube]`), y solo se importan si el módulo está encendido.

Dos dependencias entre módulos: separar los datos por usuario exige la autenticación, y las claves de IA por usuario exigen la base de datos. La base de datos y el almacén de Azure no se exigen entre sí.

## 4. Alternativas con menos cambios y menos componentes

Antes de la arquitectura completa hay caminos más ligeros. Van de menos a más:

| Alternativa | Cambios en el código | Componentes nuevos | Qué se obtiene | Límite |
|---|---|---|---|---|
| 1. Compartir la carpeta del análisis | Ninguno | Una carpeta compartida (OneDrive, Google Drive) | Los demás abren el reporte con su video desde la carpeta sincronizada | Cada quien analiza en su computadora; no hay página web |
| 2. Una computadora del grupo con acceso privado | Ninguno o uno pequeño | Un túnel o red privada con inicio de sesión | Todos usan la misma Mírame desde el navegador. YouTube sale de una conexión de casa, sin el bloqueo de los centros de datos | Esa computadora debe estar encendida; todos ven todo |
| 3. Una máquina virtual con Docker Compose | Ninguno o uno pequeño | Una máquina virtual y un proxy con inicio de sesión | Lo mismo que la 2, pero en la nube. El mismo archivo sirve en Azure, en AWS o en un servidor propio | Costo fijo al mes; todos ven todo; YouTube sale de un centro de datos |
| 4. Opción A (sección 5) | Varios, pequeños | Container Apps, volumen compartido y autenticación | Datos separados por usuario | Una sola réplica |
| 5. Opción C (sección 5) | Un módulo «publicar» y un servicio pequeño | Un contenedor y un almacén de archivos; sin Keycloak ni base de datos | Reportes publicados con enlace y contraseña, sin cómputo en la nube | Cada quien que analiza instala Mírame |
| 6. Opción B (sección 5) | La capa completa | Web, trabajadores, PostgreSQL, almacenamiento y autenticación | Servicio para muchos usuarios | El mayor costo y mantenimiento |

**Qué es «uno pequeño».** La app solo acepta peticiones dirigidas a `127.0.0.1` o `localhost`. Un proxy en la misma máquina puede reescribir las cabeceras `Host` y `Origin` y entonces no hace falta tocar el código; es más limpio añadir un ajuste con los dominios permitidos. En los dos casos la protección pasa a ser el inicio de sesión del proxy. No se probó.

**Cómo ahorrar componentes**

- **Keycloak solo donde hay cuentas.** Va en las alternativas con inicio de sesión (sección 7); en la 2 y la 3 el proxy valida contra Keycloak. Las publicaciones de la opción C no lo necesitan en su primera etapa.
- **Sin base de datos propia de Mírame.** Una carpeta por usuario y los archivos de siempre alcanzan mientras no haya cuotas ni análisis compartidos entre personas. Keycloak sí necesita su PostgreSQL.
- **Sin almacén de objetos.** Un volumen compartido basta al principio.
- **Sin trabajadores aparte.** La cola en memoria de hoy sirve con una réplica que no se apague.

**Para un grupo de predicación**, las alternativas 2 y 3 dan casi todo con el mínimo: una sola Mírame compartida, sin separar datos por usuario. La 2 además evita el problema de YouTube.

## 5. Tres formas de hacerlo

### Opción A. Mínima: la misma app detrás de un proxy de autenticación

```
Internet ─ entrada HTTPS ─ proxy de autenticación ─ app Mírame ─ volumen compartido
                                   │                    │
                               Keycloak            una carpeta por usuario
```

- **Autenticación:** un proxy delante (por ejemplo oauth2-proxy) valida la sesión con Keycloak y pasa a la app quién es el usuario.
- **Datos:** la app elige la carpeta de ese usuario dentro de un volumen compartido.
- **Trabajos:** la cola en memoria de hoy, con una réplica que no se apaga.
- **Cambios en el código:** permitir otra dirección y dominio, leer el usuario de una cabecera de confianza, cerrar las rutas de archivo del servidor, ocultar Ajustes y dividir la subida en partes.

Alcanza para un grupo pequeño, como uno de predicación. No escala a varias réplicas y un reinicio pierde el trabajo en curso.

### Opción B. Completa: web, trabajadores y base de datos

```
Internet ─ entrada HTTPS ─ web (API y páginas) ─ PostgreSQL ─ trabajadores
                              │                                   │
                          Keycloak                     almacén de objetos o volumen
```

- **Web:** recibe las peticiones, valida el token y no guarda estado.
- **Trabajadores:** toman los análisis de una cola y los procesan. Se pueden tener varios.
- **Cola:** una tabla de PostgreSQL basta; no hace falta un servicio de colas.
- **Base de datos:** usuarios, análisis, trabajos y consumo, con migraciones de Alembic.
- **Almacenamiento:** los videos y reportes, con enlaces temporales para subir y ver.

Es la que conviene si esperas muchos usuarios, quieres cuotas o compartir análisis entre personas.

### Opción C. Híbrida: analizar en local, publicar con enlace y contraseña

La app de escritorio hace todo el trabajo, como hoy, y publica el resultado en la nube. Quien recibe el enlace entra con una contraseña y ve el reporte. La nube no descarga de YouTube, no procesa video y no llama a la IA.

**Decisión.** En la primera etapa las publicaciones no usan Keycloak. Se protegen con un enlace difícil de adivinar y una contraseña por publicación. Keycloak llega en una etapa posterior, para que cada usuario controle a sus invitados, y en las opciones A y B, si algún día la nube también analiza.

```
Computadora del usuario                       Nube
┌───────────────────────────┐      ┌──────────────────────────────────┐
│ Mírame de escritorio      │      │ Servicio de publicaciones        │
│  · descarga y analiza     │ ───► │  · recibe y guarda la publicación│
│  · usa sus claves de IA   │      │  · pide la contraseña al visitante│
│  · publica, actualiza     │      │  · muestra el reporte y el video │
│    y despublica           │      │  · almacén de archivos           │
└───────────────────────────┘      └──────────────────────────────────┘
                                              ▲
                          quien revisa: enlace + contraseña, sin instalar nada
```

**Qué se publica.** La carpeta del análisis: `reporte.html`, `video.mp4` (el recorte), `resumen.json`, `estructura.json` y los CSV. Pesa entre 160 y 275 MB, casi todo el video. El video original no se sube.

**Dos secretos distintos**

| Secreto | De quién | Para qué | Dónde se guarda |
|---|---|---|---|
| Clave de publicador | De quien publica; la entrega quien administra el servicio | Publicar, actualizar, despublicar y listar sus publicaciones | En la computadora del usuario, en `configuracion.json`. En la nube, solo su huella |
| Contraseña de la publicación | La elige quien publica, una por publicación | Ver ese reporte | En la nube, solo su huella. El usuario se la pasa a quien quiera |

La clave de publicador existe para que no cualquiera en internet pueda subir videos al servicio. No es una cuenta: no hay registro, correo ni roles.

**Publicar, desde la app de escritorio**

1. **Configurar una vez:** la dirección del servicio y la clave de publicador.
2. **Publicar:** un botón en la Biblioteca, o `mirame publicar <análisis>`. Se elige la contraseña y, si se quiere, una fecha de caducidad.
3. **Subir:** los archivos van al almacén, el video en partes para poder reanudar si se corta.
4. **Compartir:** la app muestra el enlace para copiarlo. La contraseña se entrega por otro medio.

La app recuerda qué análisis están publicados y ofrece tres acciones:

- **Actualizar:** vuelve a subir el análisis (por ejemplo, tras regenerar la estructura). El enlace y la contraseña no cambian. La versión nueva sustituye a la anterior cuando terminó de subir, para que nadie vea un reporte a medias.
- **Cambiar la contraseña:** deja fuera a quien tenía la anterior.
- **Despublicar:** borra los archivos de la nube. El enlace deja de funcionar. El análisis local no se toca.

**Ver, desde cualquier navegador**

1. Se abre el enlace, del tipo `https://<servicio>/p/<identificador>`.
2. Se escribe la contraseña.
3. Se ve el mismo reporte de siempre, con el video. Sin instalar nada y sin cuenta.

**Cómo se protege**

- **El identificador del enlace es aleatorio y largo**, imposible de adivinar o de recorrer. No hay una lista pública de publicaciones.
- **Las contraseñas y las claves se guardan como huella** (con una función lenta como scrypt, que trae la biblioteca estándar de Python), nunca en claro.
- **Intentos limitados** por publicación, para que no se pueda probar contraseñas sin fin.
- **Sesión corta:** tras acertar la contraseña, una cookie firmada da acceso solo a esa publicación durante unas horas. El reporte y el video se sirven solo con esa cookie.
- **Siempre por HTTPS.**
- **Límites por publicador:** tamaño por publicación y espacio total, para evitar abusos.
- **Caducidad opcional:** la publicación se borra sola al llegar la fecha.

**Qué hay que construir**

| Pieza | Dónde | Qué es |
|---|---|---|
| Módulo «publicar» | App de escritorio | Opcional y apagado por defecto: la configuración, el botón, el comando y las tres acciones. El núcleo no cambia |
| Servicio de publicaciones | Nube | Un servidor pequeño: recibir, actualizar, borrar y listar para quien publica; contraseña y reporte para quien visita |
| Almacén | Nube | El de la sección 9. Cada publicación es una carpeta con sus archivos y una ficha (título, dueño, huella de la contraseña, fechas) |

**Lo que se ahorra**

- **Keycloak y PostgreSQL:** no hacen falta. La ficha de cada publicación vive junto a sus archivos.
- **YouTube:** la descarga sale de la conexión de casa de cada usuario.
- **Cómputo:** la nube no procesa video, y el servicio puede apagarse cuando nadie lo usa.
- **Claves de IA:** nunca salen de la computadora.
- **Dependencias:** el servicio puede hacerse solo con la biblioteca estándar, como el servidor actual. Solo el almacén de Azure pide un paquete extra.

El despliegue queda en un contenedor pequeño y un almacén de archivos.

**Lo que no da**

- **No hay cuentas para quien visita.** Quien tiene el enlace y la contraseña puede pasarlos a otro. Para cortar el acceso se cambia la contraseña o se despublica.
- **No se sabe quién vio el reporte**, solo que alguien entró con la contraseña.
- **Cada persona que analiza instala Mírame.**
- **Alguien administra las claves de publicador:** crearlas y revocarlas, con un comando.

**Qué se necesita en Azure**

| Recurso | Para qué | Notas |
|---|---|---|
| Grupo de recursos | Agrupar todo lo demás | |
| Entorno de Container Apps | Donde corre el contenedor | Trae su espacio de registros (Log Analytics) |
| Una Container App | El servicio de publicaciones, con entrada HTTPS pública | Tamaño pequeño. Mínimo de réplicas en 0: se apaga sola cuando nadie la usa y no se cobra mientras está apagada |
| Cuenta de almacenamiento con un contenedor de blobs privado | Los archivos de cada publicación | Sin acceso público: todo sale por el servicio o por enlaces temporales |
| Un registro de imágenes | De donde Container Apps toma la imagen | Azure Container Registry, o uno externo como el de GitHub para no depender de Azure |
| Secretos de la Container App | La clave con que se firman las sesiones y la credencial del almacenamiento | Key Vault es opcional |

No se necesitan Keycloak, PostgreSQL, Azure Files, colas, trabajos (Jobs) ni GPU.

Opcionales:

- **Dominio propio y su certificado.** Sin ellos el servicio ya tiene una dirección HTTPS de Azure.
- **Regla de ciclo de vida** en el almacenamiento, para borrar publicaciones caducadas o restos de subidas a medias.
- **Alertas** de gasto y de espacio usado.

Tres detalles de Azure que condicionan el diseño:

- **Las subidas no deben pasar por el contenedor.** La entrada corta cada petición a los 240 segundos, y un video de 200 MB puede tardar más. La app de escritorio sube directo al almacenamiento con un enlace temporal que le da el servicio.
- **El video se ve con un enlace temporal** del almacenamiento, que el servicio entrega solo a quien ya escribió la contraseña. Así el contenedor no transmite el video y puede ser pequeño.
- **El almacenamiento de blobs no se monta como carpeta** en Container Apps: el servicio lo usa desde el código, con la implementación `azure` del almacén (sección 9).

El costo lo marcan dos cosas: los GB guardados (unos 0,2 a 0,3 GB por publicación) y el tráfico de salida cuando alguien ve el video. El contenedor casi no cuesta si pasa apagado la mayor parte del tiempo. No se consultaron precios.

No se verificó en esta consulta el certificado gestionado para dominios propios ni el detalle de los enlaces temporales de Azure; son funciones conocidas, pero hay que confirmarlas al implementar.

**Por etapas**

1. El servicio de publicaciones y `mirame publicar`, `actualizar` y `despublicar` desde la terminal.
2. El botón y las acciones en la Biblioteca de la app.
3. Caducidad y límites por publicador.
4. **Etapa aparte: invitados con Keycloak** (ver abajo).
5. Más adelante, si hace falta: comentarios de quien revisa, anclados al minuto.

**Etapa posterior: invitados en lugar de contraseña**

La contraseña es simple, pero quien la tiene puede pasarla y no se sabe quién entró. La opción más robusta es que cada usuario controle quiénes son sus invitados. Sería una etapa distinta, porque trae cuentas, y con ellas Keycloak y la base de datos.

Qué permitiría:

- **Invitar por correo** a una publicación en particular, o a un espacio de trabajo, que es el conjunto de las publicaciones de un usuario.
- **Quitar a un invitado** en cualquier momento, con efecto inmediato y sin cambiar nada para los demás.
- **Saber quién vio cada reporte.**

Cómo se reparte el trabajo:

| Pieza | Qué hace |
|---|---|
| Keycloak | Comprueba quién es el visitante: inicio de sesión con Google, Facebook u otro, y correo verificado |
| Base de datos de Mírame | Guarda de quién es cada espacio y cada publicación, y quién está invitado a qué. Keycloak no conoce las publicaciones |
| Servicio de publicaciones | Antes de mostrar un reporte comprueba que el visitante sea el dueño o un invitado |

Tablas que añadiría Alembic en esa etapa: `espacios`, `publicaciones` e `invitados` (a una publicación o a un espacio).

Para que esa etapa sea una ampliación y no una reescritura, la primera etapa debe cuidar tres cosas:

- **El tipo de acceso es un campo de la ficha** de cada publicación. Hoy vale «contraseña»; después podrá valer «invitados». Las dos formas pueden convivir.
- **Toda comprobación de acceso pasa por un solo lugar** del servicio.
- **La clave de publicador identifica a un dueño.** Cuando haya cuentas, esa clave se asocia a la cuenta de Keycloak del usuario y sus publicaciones pasan a su espacio.

Lo que añadiría en Azure esa etapa: un contenedor para Keycloak, siempre encendido, y un servidor de PostgreSQL para Keycloak y para Mírame.

**Por verificar.** Que la imagen del servicio pueda prescindir de MediaPipe y yt-dlp: hoy son dependencias del paquete, aunque el servidor solo las carga al analizar.

La alternativa 1 de la sección 4, compartir la carpeta del análisis, es esta misma idea sin escribir código.

## 6. Componentes y su equivalente

| Pieza | En Azure | En AWS (equivalente habitual; no verificado aquí) | Opciones A, B o C |
|---|---|---|---|
| Contenedores | Azure Container Apps | ECS con Fargate o App Runner | Todas |
| Imágenes | Azure Container Registry | ECR | Todas |
| Autenticación | Keycloak en un contenedor | Keycloak en un contenedor | A, B y la etapa de invitados de C |
| Base de datos | Azure Database for PostgreSQL | RDS para PostgreSQL | A, B y la etapa de invitados de C |
| Volumen compartido | Azure Files | EFS | A |
| Almacén de objetos | Azure Blob Storage | S3 | B y C |
| Secretos | Secretos de Container Apps o Key Vault | Secrets Manager | Todas |
| Registros | Log Analytics | CloudWatch | Todas |

### Lo que hay que saber de Azure Container Apps

- **Tiempo por petición:** 240 segundos. Analizar tarda más, así que el trabajo debe ir en segundo plano, como ya va. Una subida grande también puede pasar ese tiempo.
- **Tamaño por réplica:** en el perfil de consumo, hasta 4 núcleos y 8 GiB. Los perfiles dedicados van de 4 a 32 núcleos.
- **Disco temporal:** hasta 8 GiB con más de un núcleo, y se pierde al apagarse la réplica.
- **Almacenamiento persistente:** se puede montar Azure Files. Azure Blob no se puede montar: se usa desde el código.
- **Escala a cero:** por defecto el mínimo de réplicas es 0. Con la cola en memoria hay que subirlo a 1, o el trabajo en curso se pierde. Esto último es una deducción: la documentación no dice qué pasa con el trabajo en curso.
- **Trabajos (Jobs):** existen para tareas que terminan, pero atan el diseño a Azure. Un trabajador que consulta una cola funciona en cualquier nube.
- **Autenticación integrada:** admite Microsoft, Google, Facebook, GitHub, X y cualquier proveedor OpenID Connect. No se usará: es propia de Azure (ver sección 7).

## 7. Autenticación: Keycloak

**Decisión.** Donde haya cuentas, la autenticación y la administración de permisos irán en Keycloak. Eso ocurre en dos casos: la etapa de invitados de las publicaciones (opción C) y las opciones A y B, si la nube llega a analizar. La primera etapa de las publicaciones no lo usa: lleva una contraseña por publicación. Las razones para Keycloak:

- **No depende de la nube.** Es el mismo contenedor en Azure, en AWS o en un servidor propio.
- **Reúne los proveedores de inicio de sesión.** Se configuran en Keycloak y la app no se entera de cuáles hay.
- **Administra los permisos en un solo lugar.** Usuarios, roles y grupos se manejan desde su consola, no en el código de Mírame.

### Lo que ofrece, según su documentación

- **Proveedores sociales incluidos:** Google, Facebook, Microsoft, GitHub, GitLab, Bitbucket, Instagram, LinkedIn, Twitter, PayPal, Stack Overflow y OpenShift. Apple no aparece en la lista consultada.
- **Proveedores genéricos:** cualquiera que hable OpenID Connect, OAuth 2 o SAML 2.
- **Roles y grupos:** roles por aplicación, roles compuestos (un rol que agrupa otros) y grupos de usuarios que heredan roles.
- **Cuentas:** registro por cuenta propia, verificación de correo, cambio de contraseña y una consola donde cada usuario administra su cuenta.
- **Configuración exportable:** un reino (clientes, roles y proveedores) se exporta a un archivo y se importa al arrancar con `--import-realm`. Si el reino ya existe, la importación se salta.

La versión más reciente que muestra la documentación es la 26.8.2.

### Lo que le toca a Mírame

Keycloak dice quién es el usuario y qué roles tiene. Su documentación lo plantea así: esos datos permiten que la aplicación «decida los permisos de acceso». Por eso quedan dos cosas del lado de la app:

- **Comprobar el rol en cada petición.** Por ejemplo, quién puede borrar un análisis o cambiar las cuotas.
- **Saber de quién es cada análisis.** Keycloak no conoce los análisis. La pertenencia y con quién se comparte van en la base de datos de Mírame (sección 8).

Una propuesta de roles para empezar, a ajustar:

| Rol | Puede |
|---|---|
| `predicador` | Crear análisis y ver los suyos |
| `revisor` | Ver los análisis del grupo al que pertenece |
| `administrador` | Ver todo, borrar, y manejar cuotas y usuarios |

Los grupos de Keycloak servirían para separar congregaciones o grupos de predicación.

No se verificó en esta consulta en qué campo del token llegan los roles; la guía tiene una sección sobre eso («Role mappings in the token») que habrá que leer al implementar.

### Lo que exige operarlo

- **Base de datos propia.** La que trae para desarrollo «no es adecuada para producción». PostgreSQL está entre las admitidas; puede ir en el mismo servidor que la de Mírame, en una base aparte.
- **HTTPS siempre**, y se recomienda ponerlo detrás de un proxy inverso. En Container Apps lo da la entrada de la plataforma.
- **Arranque de producción.** El modo `start-dev` «debe evitarse estrictamente». Se recomienda construir la imagen optimizada (`kc build`) y arrancar con `start --optimized`.
- **Más de una instancia** requiere configurar su caché distribuida (JGroups e Infinispan). Con una sola instancia no hace falta.
- **Mantenimiento:** un contenedor siempre encendido y sus actualizaciones de seguridad.
- **El reino como archivo en el repositorio**, sin secretos, para levantar la misma configuración en cualquier nube. La exportación desde la consola enmascara contraseñas y secretos; hay que darlos aparte.

Sobre Keycloak en Azure Container Apps, reportes de su comunidad dicen que funciona y que el HTTPS lo pone la entrada de la plataforma. No se probó.

### Alternativas descartadas

| Opción | Por qué no |
|---|---|
| Autenticación integrada de Azure Container Apps | No existe igual en AWS y no administra roles |
| Servicio gestionado (Entra External ID, Cognito) | Uno distinto por nube |
| Validar directo contra Google o Microsoft desde un proxy | Un solo proveedor, sin roles ni administración de usuarios |

Aun así conviene que el código de Mírame dependa solo de OpenID Connect, no de Keycloak en particular: es lo que mantiene abierta la puerta a cambiar.

## 8. Base de datos y Alembic

**Decisión.** La base de datos es un módulo opcional, también en la nube: PostgreSQL con SQLAlchemy y migraciones de Alembic, encendida con una variable de entorno (sección 3). En esta primera etapa su único propósito es llevar los datos de cada usuario por separado.

### Con y sin base de datos

Separar los datos por usuario no exige la base de datos: basta que cada usuario tenga su carpeta en el almacén (sección 9) y que la app solo lea la del usuario de la sesión.

| | Sin base de datos | Con base de datos |
|---|---|---|
| Separación por usuario | Por carpeta en el almacén | Por carpeta y por el índice |
| Biblioteca | Se arma listando la carpeta del usuario, como hoy | Sale del índice; más rápida con muchos análisis |
| Trabajos | Cola en memoria: una sola réplica, y un reinicio pierde el trabajo en curso | Cola en una tabla: sobrevive a reinicios y admite varios trabajadores |
| Cuotas y consumo de IA | No hay dónde llevarlos | Posibles |
| Espacios de trabajo compartidos | No | Sí, con una migración |

Se puede empezar sin ella y encenderla después: al activarla, un paso inicial recorre el almacén y llena el índice con lo que ya existe.

### Lo que guarda cuando está encendida

| Tabla | Para qué |
|---|---|
| `usuarios` | El identificador que da Keycloak y el correo. Los roles no se copian: llegan en cada sesión |
| `analisis` | El índice de los análisis: de quién es cada uno, título, estado, fechas y dónde están sus archivos |
| `trabajos` | La cola: de quién es, tipo, estado, avance y error |

La regla es una sola, con o sin base de datos: todo se filtra por el usuario de la sesión. Nadie ve ni abre un análisis que no es suyo, salvo el rol de administrador.

`consumo`, para cuotas y costos de IA, puede esperar a una migración posterior.

### Las claves de IA de cada usuario

**Decisión.** En la nube las claves de IA son de cada usuario y se guardan cifradas en la base de datos. Por eso esta función exige que la base de datos esté encendida.

| Tabla | Para qué |
|---|---|
| `claves` | Por usuario y proveedor (Groq, OpenAI u otro): la clave cifrada, los últimos caracteres para mostrarla enmascarada y la fecha |

Cómo se protegerían:

- **Cifrado en la aplicación, no en la base de datos.** La app cifra antes de guardar y descifra al usar. Así funciona igual con cualquier PostgreSQL y un respaldo de la base no revela las claves.
- **La clave maestra vive fuera de la base de datos**, como secreto de la plataforma que llega por variable de entorno. Quien obtenga solo la base de datos no puede descifrar nada.
- **Rotación.** Se admite más de una clave maestra a la vez: la nueva cifra, las anteriores todavía descifran, y un paso vuelve a cifrar lo viejo.
- **Nunca vuelven al navegador.** Ajustes muestra la clave enmascarada, como hoy; solo se descifra en el momento de llamar al servicio de IA.
- **Fuera de los registros.** Ni las claves ni las cabeceras de autorización se escriben en los registros.
- **Borrado.** Al borrar la cuenta o quitar la clave, la fila se elimina.

Dos consecuencias:

- **El costo de la IA lo paga cada usuario** con su propia clave. El servicio no gasta, y las cuotas dejan de ser urgentes.
- **Se aparta de una regla del proyecto original**, que pide que las claves solo se escriban en `configuracion.json`. Esa regla sigue valiendo en el escritorio; en la nube la sustituye el cifrado.

### Lo que no guarda

`fotogramas.csv`, `segundos.csv`, `resumen.json`, `estructura.json`, el video y el reporte siguen siendo archivos, en el almacén de la sección 9. Es lo que el núcleo ya sabe leer y recalcular.

### Camino a los espacios de trabajo

Más adelante podrá haber varios colaboradores en un mismo espacio. Para que ese paso sea una migración y no una reescritura conviene cuidar tres cosas desde ahora:

- **Un identificador estable por usuario**, que no sea el correo. Se usa en la base de datos y en las rutas del almacén.
- **Toda la lógica de «de quién es» en un solo lugar**, no repartida por el código. Hoy responde «del usuario»; después responderá «del espacio».
- **Llegado el momento, tres pasos con Alembic:** crear `espacios` y `miembros`, darle a cada usuario su espacio personal con sus análisis, y cambiar la referencia de `analisis` de usuario a espacio.

La alternativa es crear ya un espacio personal por usuario, aunque hoy tenga un solo miembro. Ahorra esa migración a cambio de una tabla más desde el inicio. No hace falta decidirlo ahora.

### Migraciones

Cuando la base de datos está encendida, se aplican con `alembic upgrade head` al desplegar, como un paso aparte antes de arrancar la versión nueva. Funciona igual en cualquier nube.

Keycloak necesita su propia base de datos. Puede ir en el mismo servidor de PostgreSQL, en una base separada.

La instalación de escritorio no usa base de datos: sigue siendo una carpeta con archivos.

## 9. Almacenamiento

**Decisión.** Los archivos van a un almacén intercambiable. Mírame habla con una interfaz y la implementación se elige por configuración: Azure Storage en la nube, la carpeta local en la computadora, y otro proveedor si algún día hace falta.

### La interfaz

Basta con pocas operaciones:

| Operación | Para qué |
|---|---|
| Guardar un archivo | Subir el resultado de un análisis o un video |
| Traer un archivo | Bajarlo a disco para procesarlo |
| Listar y saber si existe | Armar la biblioteca |
| Borrar | Borrar un análisis o limpiar lo temporal |
| Dar un enlace temporal | Subir directo desde el navegador y ver el video sin pasar por la app |

### Las implementaciones

| Implementación | Dónde se usa | Notas |
|---|---|---|
| Carpeta local | Instalación de escritorio; también un volumen compartido en la nube | Es lo que existe hoy. No copia nada: la carpeta de trabajo es el almacén |
| Azure Blob Storage | Nube, primera etapa | Los enlaces temporales son los de Azure. No se puede montar como carpeta en Container Apps: se usa desde el código |
| S3 u otro | Si se pasa a AWS | Solo cambia la implementación |

Se elegiría con una variable de entorno, por ejemplo `MIRAME_ALMACEN=local` o `azure`. Sin esa variable, la app se comporta como hoy.

Existen bibliotecas que ya ofrecen esta interfaz para varios proveedores (por ejemplo `fsspec`). Habrá que evaluar si conviene una de ellas o escribir las dos implementaciones a mano; no se evaluó aquí.

### Cómo convive con el núcleo

ffmpeg, MediaPipe y el resto del núcleo necesitan archivos en disco. Por eso el núcleo no usa el almacén directamente:

1. Se baja lo necesario a una carpeta de trabajo temporal.
2. El núcleo procesa esa carpeta, igual que hoy.
3. Se suben los resultados al almacén y se borra la carpeta temporal.

Con la implementación local los pasos 1 y 3 no hacen nada. Así la instalación de escritorio queda idéntica.

### Dónde queda cada cosa

Las rutas dentro del almacén repiten la estructura actual, bajo una carpeta por usuario:

```
usuarios/<id del usuario>/analisis/<id del análisis>/
    reporte.html, video.mp4, resumen.json, fotogramas.csv, estructura.json…
```

En la instalación de escritorio hay un solo usuario implícito y la raíz es `~/Mirame`, como hoy.

### Tres cuidados

- **Ver el video.** Con Azure se entrega un enlace temporal y el navegador lo pide directo al almacén. Con la carpeta local lo sirve la app, como hoy.
- **Subidas grandes.** Con Azure el navegador sube directo con un enlace temporal y no toca el límite de 240 segundos por petición. Con la carpeta local en la nube habría que subir en partes.
- **No guardar el video original:** basta el recorte. Un sermón grabado con cámara puede pesar varios GB. Conviene además una regla que borre lo temporal.

## 10. Lo que habría que cambiar en el código

**En el núcleo (poco)**

- `rutas.py`: aceptar la carpeta de datos de la petición en curso.
- `web/servidor.py`: dirección y dominios permitidos por configuración; no aceptar rutas de archivo del servidor como origen.
- `pose.py`: usar el modelo incluido en la imagen si existe.

**En la capa de la nube (nuevo)**

- Identidad: validar la sesión o el token y resolver el usuario.
- Ajustes: que cada usuario vea y guarde solo sus claves, cifradas (sección 8).
- Subida en partes o con enlace temporal.
- YouTube apagado por defecto, con un ajuste para encenderlo.
- Más adelante: cuotas por usuario y registro del consumo de IA.
- Configuración: leer las variables que encienden cada módulo.
- Base de datos (opcional): los modelos de `usuarios`, `analisis` y `trabajos`, y las migraciones de Alembic.
- Almacén: la interfaz y sus implementaciones (carpeta local y Azure Blob Storage).
- En la opción B: la cola y el trabajador aparte.
- La imagen del contenedor y la descripción de la infraestructura.

## 11. Qué más necesitas

- **Costo de la IA.** Con las claves del usuario, cada quien paga su consumo y el servicio no gasta. Como referencia, un sermón de 35 minutos costó 0,98 USD con OpenAI y 0,045 USD con el plan de pago de Groq (ver [costos-openai.md](costos-openai.md) y [costos-groq.md](costos-groq.md)).
- **La clave maestra del cifrado**, guardada como secreto de la plataforma y con un plan para rotarla.
- **Dominio y certificado** para la app y para Keycloak.
- **Registro de las apps** en Google, Facebook y los demás proveedores, cada uno con sus direcciones de retorno.
- **Privacidad.** Son videos y voz de personas. Hace falta decidir cuánto tiempo se guardan, quién los ve y cómo se borran, y avisarlo.
- **Respaldos** de la base de datos y de los archivos.
- **Límites:** tamaño y duración máxima del video, y análisis simultáneos.
- **Despliegue automático:** construir la imagen, correr las pruebas, aplicar migraciones.
- **Registros y alertas:** errores, trabajos atorados, gasto de IA.

## 12. Lo que falta medir o decidir

- **Cuánto tarda un análisis en un contenedor.** En una Mac con chip de Apple la medición de un sermón de 35 minutos se estimó en unos 2 minutos. En 4 núcleos de un servidor no se ha medido.
- **Si MediaPipe corre en la imagen sin bibliotecas gráficas extra.** Se sabrá al construirla.
- **Cuántos usuarios y cuántos sermones al mes.** Define si basta la opción A o conviene la C.
- **Si YouTube se ofrece o no**, por los términos del servicio.
- **Dónde vive la capa de la nube:** en el fork o en un repositorio aparte. El proyecto original pide no sumar dependencias a la web.

## Fuentes

- yt-dlp: [preguntas frecuentes](https://github.com/yt-dlp/yt-dlp/wiki/FAQ), [extractores](https://github.com/yt-dlp/yt-dlp/wiki/Extractors), [guía de tokens de origen](https://github.com/yt-dlp/yt-dlp/wiki/PO-Token-Guide), [motor de JavaScript](https://github.com/yt-dlp/yt-dlp/wiki/EJS) y [README](https://github.com/yt-dlp/yt-dlp#readme).
- YouTube: [Términos del Servicio](https://www.youtube.com/static?template=terms) y [políticas para desarrolladores](https://developers.google.com/youtube/terms/developer-policies).
- Azure Container Apps: [entrada HTTP](https://learn.microsoft.com/en-us/azure/container-apps/ingress-overview), [perfiles de carga](https://learn.microsoft.com/en-us/azure/container-apps/workload-profiles-overview), [contenedores](https://learn.microsoft.com/en-us/azure/container-apps/containers), [almacenamiento](https://learn.microsoft.com/en-us/azure/container-apps/storage-mounts), [escala](https://learn.microsoft.com/en-us/azure/container-apps/scale-app), [trabajos](https://learn.microsoft.com/en-us/azure/container-apps/jobs) y [autenticación](https://learn.microsoft.com/en-us/azure/container-apps/authentication).
- Keycloak: [guía de administración](https://www.keycloak.org/docs/latest/server_admin/index.html), [base de datos](https://www.keycloak.org/server/db), [configuración de producción](https://www.keycloak.org/server/configuration-production), [importar y exportar](https://www.keycloak.org/server/importExport) y [contenedores](https://www.keycloak.org/server/containers).
- Keycloak en Azure, reportes de la comunidad: [foro de Keycloak](https://forum.keycloak.org/t/deploying-keycloak-docker-image-25-0-in-azure-container-app/26986) y [grupo de usuarios](https://groups.google.com/g/keycloak-user/c/iqR8PWuZsFg).
- Bloqueo desde centros de datos, guías de terceros: [dev.to](https://dev.to/aemon-cz/yt-dlp-sign-in-to-confirm-youre-not-a-bot-on-a-server-4-ways-around-it-140e) y [ytdlp.org](https://ytdlp.org/guides/fix-sign-in-to-confirm-not-a-bot).
