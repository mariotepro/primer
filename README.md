# primer
Aplicación de reserva por adelantado de clases en Aimharder

Cómo funciona por dentro, con diagramas: [docs/funcionamiento.md](docs/funcionamiento.md).

## Despliegue
1. Copia `compose.yaml` en el servidor y define estas variables de entorno, por ejemplo en un fichero `.env` a su lado:

   | Variable | Valor |
   |---|---|
   | `PRIMER_REGISTRY` | El registro de imágenes del que se descarga la app |
   | `PRIMER_KEY` | La salida de `openssl rand -base64 32 \| tr '+/' '-_'` |
   | `PRIMER_ADMIN` | El correo de AimHarder del administrador: reserva siempre primero y es el único que ve el panel de usuarios (`/admin`) |

   `PRIMER_KEY` cifra las contraseñas guardadas. Si se pierde, todos los usuarios tienen que volver a entrar.

2. Arranca la app con `docker compose up -d`.
3. Pon delante un proxy con HTTPS. Sin HTTPS no se puede entrar. El proxy tiene que añadir la dirección del visitante al final de `X-Forwarded-For`.

   Prímer solo admite conexiones desde el propio servidor. Si el proxy está en otro sitio, cambia `127.0.0.1` en `compose.yaml` por una dirección a la que solo llegue el proxy: quien se conecte sin pasar por él puede inventarse su dirección y saltarse el límite de intentos por dirección.

El servidor tiene que poder llamar por HTTPS a AimHarder y, para los avisos en el móvil, a `fcm.googleapis.com`, `*.push.apple.com`, `updates.push.services.mozilla.com` y `*.notify.windows.com`.

Los datos quedan en el volumen `data`.

## Copia de seguridad
Este comando guarda los datos fuera del volumen, sin parar la app, y conserva una copia por cada día de la semana. Se programa a diario con `cron` en el servidor, desde la carpeta de `compose.yaml` (dentro de `cron`, cada `%` se escribe `\%`):

```sh
docker compose exec -T primer python -c "import sqlite3; from pathlib import Path; Path('/tmp/copy.db').unlink(missing_ok=True); sqlite3.connect('/data/primer.db').execute(\"VACUUM INTO '/tmp/copy.db'\")" && docker compose cp primer:/tmp/copy.db backup-$(date +%u).db
```

La copia lleva las contraseñas cifradas. Para usarla hace falta la misma `PRIMER_KEY`, que se guarda aparte. Para recuperarla:

```sh
docker compose stop primer
docker compose cp backup-N.db primer:/data/primer.db
docker compose run --rm --no-deps --cap-add CHOWN -u root primer chown primer /data/primer.db
docker compose start primer
```

## Cambiar la clave
1. Crea una clave nueva y pon en `PRIMER_KEY` las dos, primero la nueva y separadas por una coma: `nueva,antigua`.
2. Vuelve a desplegar. Al arrancar, Prímer cifra todo con la nueva. Nadie tiene que volver a entrar.
3. Cuando los usuarios hayan abierto la app, quita la antigua y despliega otra vez. A quien no la haya abierto se le pedirá que entre.

Las copias de seguridad anteriores siguen necesitando la clave antigua. Si alguien ha robado la clave, no esperes para el paso 3 y avisa a los usuarios de que cambien su contraseña de AimHarder.

## Publicar una versión
Cambia `VERSION` en `web.py` y la etiqueta en `compose.yaml`; un test comprueba que coinciden. Con esa versión en lugar de `X.Y` y tu registro de imágenes en lugar de `REGISTRO`:

```sh
docker login REGISTRO
docker build --platform linux/amd64 -t REGISTRO/primer:X.Y .
docker push REGISTRO/primer:X.Y
```

Después cambia la etiqueta en el servidor y vuelve a desplegar.

## Desarrollo
```sh
pip install --require-hashes -r requirements-dev.txt
playwright install chromium
pytest -n 4 --cov
```

Las pruebas de `tests/functional` arrancan la app entera contra un AimHarder simulado, con un reloj que mueven ellas. Ninguna prueba llama al AimHarder real.

Las dependencias se cambian en los ficheros `.in` y se fijan con `uv pip compile --generate-hashes --python-version 3.13 --no-header requirements.in -o requirements.txt`, y lo mismo con `requirements-dev`.
