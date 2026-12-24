# Normas de Prímer

Valen para cualquier cambio, lo haga una persona o una IA. Si una norma estorba, se pregunta a Mariote antes de saltársela.

Cómo funciona la app: [docs/funcionamiento.md](docs/funcionamiento.md). Cómo instalarla y probarla: [README.md](README.md).

## Textos

Todo lo que lee un usuario sigue los cuatro principios de la ISO 24495-1, de lenguaje claro. Los usuarios no son técnicos.

1. **Recibe lo que necesita.** Un aviso dice qué ha pasado y, si se puede hacer algo, qué hacer.
2. **Lo encuentra.** Lo importante va primero y los títulos dicen qué hay debajo.
3. **Lo entiende.** Frases cortas, palabras corrientes y de tú. Sin palabras técnicas ni códigos.
4. **Puede usarlo.** Los botones dicen lo que hacen y los avisos nombran el botón que hay que pulsar.

Además:

- La misma palabra para lo mismo. **Programar** es pedir que Prímer reserve más tarde. **Reservar** es hacerlo ahora. **Plaza** es el sitio en la clase; en la lista de espera se tiene un **sitio**.
- El texto es cierto en todos los casos en que sale. Si alguien estaba en lista de espera, no se le dice que tenía plaza.
- Lo que escribe AimHarder se presenta como suyo, con `quote()`: «AimHarder dice: …».
- El motivo técnico va solo al Registro de actividad, que lee el administrador.
- Los fallos se avisan en una ventana al entrar en la app, nunca por correo.
- La página «Datos que guardamos» cuenta exactamente lo que hace la app. Si cambia lo que se guarda, se cambia en el mismo PR.
- Un texto nuevo importante, o un cambio de muchos, se enseña a Mariote antes de ponerlo.

Usar estas normas no permite decir que la app «cumple la ISO 24495-1»: para eso falta comprobar con lectores reales que se entiende.

## Código

- Simple: el mínimo que resuelve el problema, en funciones cortas.
- Los bucles y los reintentos tienen un límite, y toda llamada a la red tiene un tiempo máximo.
- Los datos que llegan de fuera, sobre todo de AimHarder, se comprueban antes de usarlos. Una respuesta desconocida es un fallo pasajero: no se da la clase por perdida.
- Un fallo con un usuario no afecta a los demás. Uno que no se puede tratar cierra el proceso, para que Docker lo arranque de nuevo.
- Guardar registros nunca cambia el resultado de una reserva.
- Los comentarios y los nombres van en inglés. Un comentario explica por qué, no qué.
- Al cambiar cómo se comporta la app, se actualiza `docs/funcionamiento.md`.

Antes de un cambio que afecte a las reservas: qué puede fallar, qué gravedad tiene, qué lo evita y qué prueba lo demuestra.

## Pruebas

- Cada caso de uso tiene una prueba funcional en `tests/functional`, con sus variantes y sus fallos. Usan la app entera contra un AimHarder simulado.
- El código cambiado queda cubierto al 100 %, también sus ramas.
- Nunca se prueba contra el AimHarder real desde producción, porque ya hay usuarios. Reservar o cancelar de verdad necesita el permiso de Mariote para esa clase.
- No se quita ni se salta una prueba para que pase el resto.

## Seguridad

- El repositorio es público: nada de contraseñas, claves, datos de usuarios, detalles de la infraestructura (servidores, dominios, redes) ni respuestas reales que los contengan.
- Las contraseñas se guardan cifradas y no aparecen en registros, errores ni pantallas.
