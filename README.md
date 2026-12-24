# primer
Aplicación de reserva por adelantado de clases en Aimharder

Cómo funciona por dentro, con diagramas: [docs/funcionamiento.md](docs/funcionamiento.md).

## Despliegue en Portainer
1. En **Stacks > Add stack**, pega `compose.yaml` y añade estas variables de entorno:

   | Variable | Valor |
   |---|---|
   | `PRIMER_KEY` | La salida de `openssl rand -base64 32 \| tr '+/' '-_'` |
   | `PRIMER_ADMIN` | El correo de AimHarder del administrador: reserva siempre primero y es el único que ve el panel de usuarios (`/admin`) |

   `PRIMER_KEY` cifra las contraseñas guardadas. Si se pierde o cambia, todos los usuarios tienen que volver a entrar.

2. En el Nginx Proxy Manager de clio, crea un proxy host de `primer.mariote.pro` al puerto 8001 de clio, sin certificado.
3. En el del VPS, crea otro de `primer.mariote.pro` al Nginx Proxy Manager de clio por WireGuard, con certificado y **Force SSL**. Sin HTTPS no se puede entrar.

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
docker compose run --rm --no-deps -u root primer chown primer /data/primer.db
docker compose start primer
```

## Publicar una versión
Cambia `VERSION` en `web.py` y la etiqueta en `compose.yaml`; un test comprueba que coinciden. Con esa versión en lugar de `X.Y`:

```sh
docker login code.mariote.pro
docker build --platform linux/amd64 -t code.mariote.pro/mariote/primer:X.Y .
docker push code.mariote.pro/mariote/primer:X.Y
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
