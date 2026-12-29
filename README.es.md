# Glitch

[English](README.md) · **Español**

Una mascota que vive en una tablet vieja al lado de la PC y muestra qué están haciendo mis agentes de código: Claude Code, Codex, Cursor y GitHub Copilot.

![Glitch pide permiso para ejecutar un comando, se aprueba desde la tablet, hace una pregunta y avisa cuando el agente termina](docs/demo-es.gif)

<sub>Dibujado en la PC con el código de la app de la tablet y un chat de ejemplo.</sub>

> Es un proyecto personal, hecho a medida de mi PC con Windows 11 y de una LG G Pad 7.0 (V400) con Android 5.0.2. Está publicado como documentación y para tenerlo versionado, no como un producto listo para instalar.

## Qué hace

- **Muestra el estado:** disponible, trabajando, requiere tu atención, en segundo plano, terminado o desconectado. Avisa con un sonido cuando un agente termina o te necesita.
- **Responde permisos y preguntas** desde la tablet. Las teclas de volumen también aprueban o rechazan.
- **Lista los chats** activos y recién terminados, y trae al frente en la PC el que toques.
- **Muestra la cuota de uso** de cada agente como anillos.
- **Maneja la PC:** abre apps de una lista fija, cierra las que más memoria usan y la bloquea con «Me voy».

## Cómo funciona

```text
agente ──hook──> report.py / ask.py ──> server.py (PC, puerto 4747) <──Wi-Fi── app de la tablet
```

1. Cada agente ejecuta un hook por evento. `report.py` manda sólo metadatos del estado; `ask.py` espera la respuesta a un permiso.
2. `server.py` junta las sesiones y decide qué mostrar. También lee los archivos locales de los agentes para detectar los turnos que terminan sin avisar por hook.
3. La tablet consulta `/state` y dibuja la mascota. Encuentra la PC con un aviso UDP en el puerto 4748.

| Archivo | Para qué |
| --- | --- |
| `server.py` | Bus de estado y API para la tablet |
| `report.py`, `ask.py` | Hooks de los agentes |
| `prompts.py` | Permisos y preguntas pendientes |
| `claude_interrupts.py`, `codex_completion.py`, `cursor_completion.py` | Fin de turno leído de archivos y logs locales |
| `quota.py`, `copilot_quota.py` | Cuotas de uso |
| `session_titles.py`, `chat_links.py` | Título de cada chat y enlace para abrirlo |
| `pc_actions.py`, `launcher.py`, `task_manager.py`, `icons.py` | Ventanas, apps e íconos de Windows |
| `glitch.html` | Versión web de la mascota, en `http://127.0.0.1:4747/` |
| `tablet/` | App Android nativa en Java y scripts de carga de la batería |

## Instalación

En la PC hace falta Windows y Python 3. El servidor y los hooks usan sólo la biblioteca estándar.

`install_hooks.py` **reemplaza** los hooks que ya haya en `~/.claude/settings.json`, `~/.cursor/hooks.json` y `~/.codex/hooks.json`. Conviene hacer una copia antes. Las rutas del proyecto y de Python no pueden tener espacios.

```powershell
python install_hooks.py
```

Para que el servidor arranque al iniciar sesión, sin ventana:

```powershell
.\install_task.ps1
```

La app se compila sin Gradle, con el SDK de Android y un JDK. Las versiones y rutas se ajustan al principio de `tablet/build.ps1`, que también llama a Python en `C:\Python314`.

```powershell
.\tablet\build.ps1
adb install -r tablet\build\glitch-kiosk.apk
```

La tablet necesita la clave que el servidor crea en `.glitch-key` la primera vez que arranca:

```powershell
adb push .glitch-key /sdcard/glitch-key.txt
```

Si no encuentra la PC sola, la IP se puede fijar en `/sdcard/glitch-host.txt`.

`tablet/glitch-charge.sh` mantiene la batería entre 50 % y 70 %. Necesita root y sólo se probó en la V400.

## Seguridad

Pensado para una red doméstica de confianza; no hay que exponerlo a internet.

- El servidor escucha en toda la red local, por HTTP sin cifrar.
- Responder permisos, ver comandos y manejar la PC requiere la clave de `.glitch-key`.
- Sin clave, cualquiera en la red puede leer el estado y el título de los chats en `/state`, y mandar eventos a `/event`.
- La clave, los registros y el estado guardado están en `.gitignore`: contienen títulos de chats y otros datos locales.

## Tests

```powershell
python test_glitch.py
```
