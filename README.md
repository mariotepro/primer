# primer
Aplicación de reserva por adelantado de clases en Aimharder

## Despliegue en Portainer
1. En **Stacks > Add stack**, pega `compose.yaml` y añade estas variables de entorno:

   | Variable | Valor |
   |---|---|
   | `PRIMER_KEY` | La salida de `openssl rand -base64 32 \| tr '+/' '-_'` |
   | `PRIMER_ADMIN` | El correo de AimHarder del administrador: reserva siempre primero y es el único que ve el panel de usuarios (`/admin`) |
   | `SMTP_HOST`, `SMTP_USER`, `SMTP_PASSWORD` | Opcionales: servidor (puerto 587), dirección y contraseña de la cuenta que envía los avisos por correo. Sin `SMTP_HOST` no se avisa a nadie |

   `PRIMER_KEY` cifra las contraseñas guardadas. Si se pierde o cambia, todos los usuarios tienen que volver a entrar.

2. En el Nginx Proxy Manager de clio, crea un proxy host de `primer.mariote.pro` al puerto 8001 de clio, sin certificado.
3. En el del VPS, crea otro de `primer.mariote.pro` al Nginx Proxy Manager de clio por WireGuard, con certificado y **Force SSL**. Sin HTTPS no se puede entrar.

Los datos quedan en el volumen `data`.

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
pytest --cov
```

Las dependencias se cambian en los ficheros `.in` y se fijan con `uv pip compile --generate-hashes --python-version 3.13 --no-header requirements.in -o requirements.txt`, y lo mismo con `requirements-dev`.
