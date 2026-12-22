# primer
Aplicación de reserva por adelantado de clases en Aimharder

## Instalación
1. Crea un fichero `.env` junto a `compose.yaml`. No lo subas al repositorio.

   ```sh
   echo "PRIMER_KEY=$(openssl rand -base64 32 | tr '+/' '-_')" > .env
   echo "PRIMER_ADMIN=tu-correo-de-aimharder" >> .env
   ```

   `PRIMER_KEY` cifra las contraseñas guardadas. Si se pierde o cambia, todos los usuarios tienen que volver a entrar.

2. Arranca el contenedor con `docker compose up -d --build`.

La web escucha en `127.0.0.1:8000` y necesita un proxy con HTTPS delante. Los datos quedan en el volumen `data`. Para ver qué hace, usa `docker compose logs -f`.

## Pruebas
```sh
pip install -r requirements-dev.txt
pytest --cov
```
