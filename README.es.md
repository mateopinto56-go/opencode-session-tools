[English](README.md) | Español

# opencode-session-tools

Cuatro herramientas pequeñas de línea de comandos para quien deja sesiones de [OpenCode](https://opencode.ai) en marcha. Envían un mensaje a una sesión cuando ocurre algo, esperan a que vuelva la cuota y te dicen si cabe una sesión más. La cuarta reanuda goals pausados, pero solo en versiones de OpenCode que devuelven el estado del goal; la API publicada en diciembre de 2026 no lo hace.

Las herramientas no llaman a un modelo por sí mismas, pero un mensaje de `opencode-wake` pone en marcha al agente y gasta tu cuota. `opencode-goal-resume` puede hacer lo mismo, incluso cuando solo consulta el estado de un goal; su `--dry-run` no envía nada.

Tres hablan con la **API de servicio local** de OpenCode (solo loopback). `quota-wait` funciona sola y no contacta con OpenCode. No necesitan nada más que Python.

## Pruébalo con una sola orden

```sh
uv run -q --script https://raw.githubusercontent.com/mateopinto56-go/opencode-session-tools/v0.3.0/bin/quota-wait --until +2 --margin 0 -- echo 'quota is back'
```

Espera dos segundos y ejecuta la orden una vez. Necesitas [uv](https://docs.astral.sh/uv/); no hay que clonar nada. Vale para `quota-wait`; las otras tres comparten un módulo y necesitan el clon de abajo.

![Terminal: quota-wait espera dos segundos y después ejecuta la orden, que escribe quota is back](docs/demo.gif)

| Herramienta | Qué hace |
| --- | --- |
| `bin/opencode-wake` | Envía, o encola si la sesión está ocupada, un mensaje a una sesión cuando ocurre un evento (termina un proceso, aparece un archivo, coincide una línea de un registro). Tiene frenos: antirrebote para eventos causados por la propia sesión (solo si pasas `--origin` con el ID de la sesión que causó el evento), tope diario por sesión y clave de idempotencia. Mira [qué comprueba antes de esperar](#qué-comprueba-opencode-wake-antes-de-esperar). |
| `bin/opencode-goal-resume` | Reanuda goals en pausa, por ejemplo tras reiniciar el servidor. Nunca crea ni cambia goals. Necesita una versión de OpenCode cuyo comando `goal` devuelva su estado como texto: mira [cuándo los reanuda](#cuándo-reanuda-opencode-goal-resume). |
| `bin/quota-wait` | Duerme una vez (sin sondeo) hasta la hora prevista de reinicio de la cuota (6 horas como mucho por defecto), más un margen, y después ejecuta un comando una vez. Mira [cómo espera](#cómo-espera-quota-wait). |
| `bin/session-cap` | Cuenta, solo lectura, las sesiones que trabajan ahora frente a un tope (`--cap`, o `SESSION_CAP`; 10 por defecto), con `--wait` opcional, que necesita un tope de 1 o más y no tiene límite de tiempo si no pones `--max-min`. Úsalo antes de lanzar un agente paralelo más. |

## Instalación

```sh
git clone https://github.com/mateopinto56-go/opencode-session-tools.git && cd opencode-session-tools && chmod +x bin/*
export PATH="$PWD/bin:$PATH"
```

Python 3.8+. `opencode-wake` necesita Linux o macOS (usa candados de archivo con `fcntl`), no Windows nativo. Las herramientas leen la descripción del servicio de `~/.local/state/opencode/service.json` (`{"url": "http://127.0.0.1:PUERTO", "password": "..."}`); cámbialo con `OPENCODE_SERVICE_JSON`. El estado (registros de los frenos) va a `~/.local/state/opencode-session-tools` (`OPENCODE_TOOLS_STATE`). La credencial solo se envía al servicio local; no se imprime ni se registra, no se siguen redirecciones y se rechazan las URL que no sean loopback. Hay archivos de ejemplo en `examples/`.

## Lo instalamos por ti

¿Prefieres no montarlo tú? Lo hacemos por ti:

- conectamos las herramientas a tu servidor de OpenCode: avisos cuando termina un proceso, aparece un archivo o una línea de log coincide, reanudar goals tras un reinicio (si tu versión de OpenCode lo permite), esperas de cuota y tope de sesiones;
- ajustamos las guardas (antirrebote, topes diarios, claves de idempotencia) a tu carga de trabajo;
- lo dejamos probado, documentado y entregado a tu equipo.

Cuéntanos qué usas hoy y te respondemos con alcance y plazo antes de empezar: [Lo instalamos por ti](https://github.com/mateopinto56-go/agent-ops-toolkit/blob/main/docs/lo-instalamos.md?utm_source=github&utm_medium=readme&utm_campaign=opencode-session-tools).

## Ejemplos

Avisar a una sesión cuando termina una compilación larga, en cola si está ocupada. La misma clave se envía a la misma sesión como mucho una vez en 24 horas (`--key-hours`). Si se pierde la respuesta, el mensaje puede haber llegado: la herramienta lo dice, sale con 1 y da la clave por enviada; para enviarlo otra vez de todos modos, añade `--key-hours 0`:

```sh
opencode-wake --session session-example --message "build finished, check the result" --after-pid 12345 --key build-42
```

Ver las sesiones de una lista sin enviar nada; quita `--dry-run` para consultar el estado de cada goal y reanudar los pausados:

```sh
opencode-goal-resume --file examples/sessions.example.txt --dry-run
```

Esperar al reinicio de la primera cuenta (6 horas como mucho por defecto, más el margen) y ejecutar el trabajo una vez; añade `--dry-run` antes del `--` para ver antes la espera:

```sh
quota-wait --accounts examples/accounts.example.json --margin 60 -- ./run-job.sh
```

Lanzar otro agente solo si trabajan menos de 8:

```sh
session-cap --cap 8 --wait --max-min 30 && ./launch-agent.sh
```

Antes de ejecutarlos, cambia `session-example`, `12345`, `./run-job.sh` y `./launch-agent.sh` por tu ID de sesión, tu ID de proceso y tus scripts (los dos scripts no están en este repositorio). `opencode session list`, ejecutado en la carpeta de tu proyecto, muestra los ID de sus sesiones. **La línea de `quota-wait` duerme unas 6 horas** con el archivo de cuentas de ejemplo: todas las cuentas están agotadas hasta 2030, así que la espera es el tope `--max-wait` (21600 s por defecto) más `--margin`. Añade `--dry-run` antes de `--` para ver la espera sin dormir ni ejecutar la orden.

Los códigos de salida están en el `--help` de cada herramienta (por ejemplo `opencode-wake`: 10 significa que un freno omitió el mensaje, 124 que se agotó la espera).

## Qué comprueba `opencode-wake` antes de esperar

- Que puede escribir en su registro y que OpenCode tiene la sesión. Si no, se detiene ahí con código 1: no te enteras horas después de que el mensaje no podía llegar.
- Si OpenCode no responde, un aviso lo dice y la espera sigue, porque OpenCode puede estar en marcha cuando ocurra el evento. Si no lo está, el mensaje no se envía y el código es 1.
- Con `--after-line` solo cuentan las líneas escritas después de empezar. Si el archivo aún no existe, un aviso lo dice.
- Con `--after-pid`, un proceso que no está en marcha cuenta como terminado, así que el mensaje se envía al momento. El evento que va escrito en el mensaje dice entonces que el proceso no estaba en marcha al empezar la espera.
- `--dry-run` espera al evento, comprueba la sesión y las guardas, y no envía nada. No comprueba si puede escribir en el registro. Sin evento responde al momento, así que sirve para comprobar un ID de sesión:

```sh
opencode-wake --session session-example --message "test" --dry-run
```

## Cómo espera `quota-wait`

- Duerme una vez (sin sondeo) hasta la hora prevista de reinicio de la cuota, más un margen (120 s por defecto), y después ejecuta un comando una vez (al momento si ya hay una cuenta disponible). Toma la hora de un JSON con horas de reinicio o de `--until`.
- La espera sin el margen tiene un tope de 6 horas por defecto (`--max-wait`): si el reinicio es más tarde que el tope más el margen, el comando se lanza antes de que vuelva la cuota.
- Sin hora de reinicio espera 30 minutos (`--no-data`) más el margen.
- `--margin` puede ser negativo, para empezar un poco antes (`--margin=-30`); si es más largo que la espera, el comando se ejecuta al momento.
- Si el comando no se encuentra, lo dice antes de esperar (código 127).
- Con el comando en marcha, SIGTERM, SIGHUP y SIGINT enviadas a `quota-wait` pasan a él y a los procesos que haya lanzado, y el código de salida es 128 más la señal; con `nohup`, SIGHUP sigue ignorada.
- Si la señal va a todo el grupo de procesos, como con `timeout` o systemd, el comando la recibe dos veces.
- Ctrl-C llega al comando como si lo hubieras lanzado directamente.

## Cuándo reanuda `opencode-goal-resume`

- Reanuda goals pausados (por ejemplo tras reiniciar el servidor), solo en versiones de OpenCode que tengan un comando `goal` y devuelvan su estado como texto en una respuesta JSON.
- Primero consulta el estado y reanuda una sesión solo cuando esa respuesta contiene «goal paused»; nunca crea ni cambia goals.
- La API publicada en diciembre de 2026 no devuelve texto para los comandos: ahí no se reanuda nada y la herramienta avisa con un error y sale con 1.

## Límites

Los endpoints usados (`/api/session/active`, `/api/session/{id}`, `/api/session/{id}/prompt`, `/api/session/{id}/command`) pertenecen a la versión de OpenCode que ejecutes y pueden cambiar; las pruebas usan un servicio local falso, no uno real. Si una respuesta no trae los datos de sesión que esperan, `session-cap` y `opencode-wake` dan un error del servicio (salida 3 y 1) en vez de entender que no trabaja nadie. `session-cap --match` filtra sobre el registro de la sesión como texto JSON, lo cual es una heurística.

## Pruebas

```sh
bash tests/run.sh
```

## Licencia

MIT, ver [LICENSE](LICENSE).
