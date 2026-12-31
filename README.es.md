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
- **Funciona como monitor extra** de Windows, táctil y sólo por USB. Mientras tanto, Glitch sólo hace sus sonidos y los agentes preguntan en la PC.

## Cómo funciona

```text
agente ──hook──> report.py / ask.py ──> server.py (PC, puerto 4747) <──USB o Wi-Fi── app de la tablet
```

1. Cada agente ejecuta un hook por evento. `report.py` manda sólo metadatos del estado; `ask.py` espera la respuesta a un permiso.
2. `server.py` junta las sesiones y decide qué mostrar. También lee los archivos locales de los agentes para detectar los turnos que terminan sin avisar por hook.
3. La tablet consulta `/state` y dibuja la mascota. Con el cable USB conectado lo hace por ahí (puerto 4751, con `adb reverse`), y si no, por Wi-Fi: encuentra la PC con un aviso UDP en el puerto 4748. El cambio es solo, y vale para los estados, los sonidos, los permisos y los botones. Hace falta `adb` en la PC y la depuración USB permitida en la tablet.

| Archivo | Para qué |
| --- | --- |
| `server.py` | Bus de estado y API para la tablet |
| `report.py`, `ask.py` | Hooks de los agentes |
| `prompts.py` | Permisos y preguntas pendientes |
| `claude_interrupts.py`, `codex_completion.py`, `cursor_completion.py` | Fin de turno leído de archivos y logs locales |
| `quota.py`, `copilot_quota.py` | Cuotas de uso |
| `session_titles.py`, `chat_links.py` | Título de cada chat y enlace para abrirlo |
| `pc_actions.py`, `launcher.py`, `task_manager.py`, `icons.py` | Ventanas, apps e íconos de Windows |
| `monitor.py`, `touch_input.py`, `virtual_display.py`, `monitor_driver.ps1` | Monitor extra: video por USB, los toques y la pantalla virtual que muestra |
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

### Monitor extra

Necesita `ffmpeg`, una placa NVIDIA y `adb` con la depuración USB permitida en la tablet. El monitor lo crea [Virtual Display Driver](https://github.com/VirtualDrivers/Virtual-Display-Driver) 26.12.3 (`VirtualDisplayDriver-x64.Driver.Only.zip`). En una PowerShell de administrador, con la carpeta descomprimida:

```powershell
.\monitor_driver.ps1 -Source <carpeta>
```

`.\monitor_driver.ps1 -Uninstall` lo quita. Con el cable conectado, la tablet se suma sola al escritorio como monitor. Desenchufarlo la saca al instante. Tres dedos apoyados un segundo la sacan hasta que se toque el botón de pantalla del menú o se reconecte el cable. Con la PC bloqueada vuelve Glitch.

Mientras tanto la tablet es una pantalla táctil de Windows: un toque es un clic, deslizar desplaza, mantener apretado es clic derecho y dos dedos hacen zoom. Windows no deja tocar así las ventanas de administrador.

Glitch usa su propio servidor de `adb` en el puerto 5038 con `ADB_USB_LEGACY=1`, porque `adb` 37 no lista una tablet con el driver de LG de 2014. No hay que usar `adb reverse --list` con el túnel abierto: tumba el `adbd` de Android 5.0.2.

## Seguridad

Pensado para una red doméstica de confianza; no hay que exponerlo a internet.

- El servidor escucha en toda la red local, por HTTP sin cifrar.
- Responder permisos, ver comandos y manejar la PC requiere la clave de `.glitch-key`.
- Sin clave, cualquiera en la red puede leer el estado y el título de los chats en `/state`, y mandar eventos a `/event`.
- El video del monitor extra va sólo por el cable USB: su puerto, el 4750, escucha en `127.0.0.1` y pide la clave. Los toques vuelven por ahí y sólo llegan a ese monitor.
- Por el cable, los estados y permisos van por el 4751, que también escucha sólo en `127.0.0.1` y no contesta nada sin la clave.
- La clave, los registros y el estado guardado están en `.gitignore`: contienen títulos de chats y otros datos locales.

## Tests

```powershell
python test_glitch.py
python test_monitor.py
```
