# Cómo funciona Prímer

Prímer reserva clases en AimHarder en cuanto se abren, tres días antes de la hora de la clase.

## Las piezas

La app es un solo programa con tres partes que trabajan a la vez: la web, el reservador y el vigilante. Comparten una base de datos.

```mermaid
flowchart LR
    U([Usuario]) -->|"elige, cancela y consulta"| W["<b>Web</b><br>web.py"]
    A([Administrador]) -->|"además, usuarios y registro"| W
    subgraph P["Prímer, en un contenedor Docker"]
        W <--> D[("<b>Base de datos</b><br>store.py")]
        R["<b>Reservador</b><br>booker.py"] <--> D
        V["<b>Vigilante</b><br>watcher.py"] <--> D
        R -.->|"comprueba la plaza"| V
        W -.->|"alguien ha entrado<br>o cancelado"| V
        W --> C["<b>Cliente de AimHarder</b><br>aimharder.py"]
        R --> C
        V --> C
    end
    C <--> H[["AimHarder"]]
```

| Pieza | Qué hace | Cuándo |
|---|---|---|
| Web | Enseña el horario y las clases, guarda lo que se pide y cancela plazas | Cuando alguien la usa |
| Reservador | Pide las plazas | Mira cada segundo si hay alguna clase a punto de abrirse |
| Vigilante | Lee el horario de los próximos días y las plazas de cada usuario | Cada 30 minutos de 6:30 a 21:00. También al arrancar, al entrar alguien, tras reservar y tras cancelar |
| Cliente de AimHarder | Es lo único que habla con AimHarder. Comprueba que cada respuesta tenga lo esperado | Cuando lo usan las otras tres |
| Base de datos | Guarda usuarios, clases pedidas, horario y registro. Las contraseñas van cifradas | Siempre |

Si se para el reservador o el vigilante, la app se cierra y Docker la vuelve a arrancar. Lo pedido sigue guardado.

## Cómo se reserva una clase

```mermaid
flowchart TD
    A["El usuario pulsa <b>Programar</b> o <b>Reservar</b>"] --> B["La clase queda guardada como programada"]
    B --> C{"¿Falta un minuto o menos<br>para que se abra?"}
    C -->|No| C
    C -->|Sí| D["Abre la sesión de cada usuario en AimHarder"]
    D --> E["A la hora exacta, por turno:<br>primero el administrador y luego por orden de petición"]
    E --> F{"¿Hubo un error antes<br>o la clase ya estaba abierta?"}
    F -->|Sí| G{"¿Ya tiene la plaza?"}
    F -->|No| H["Pide la plaza"]
    G -->|No| H
    G -->|Sí| OK
    H --> I{"¿Qué contesta AimHarder?"}
    I -->|"Reservada o en lista de espera"| OK["Se guarda el resultado"]
    OK --> V["El vigilante comprueba que la plaza existe"]
    I -->|"Todavía no está abierta"| W["Espera y repite"]
    I -->|"Error o respuesta rara"| X{"¿Lleva 5 errores seguidos?"}
    X -->|No| W
    X -->|Sí| Y["Deja pasar a los demás y sigue probando"]
    Y --> W
    W --> Z{"¿Ha empezado la clase?"}
    Z -->|No| F
    Z -->|Sí| K
    I -->|Penalización| N{"¿Acaba antes de la clase?"}
    N -->|Sí| O["Lo vuelve a intentar cuando acabe"]
    O --> M
    N -->|No| K
    I -->|"Espera también llena, tarifa,<br>pago u otro motivo"| K["No reservada"]
    K --> M["Ventana de aviso la próxima vez que entre"]
```

- **Esperas:** 2 segundos entre intentos. Pasan a 30 segundos si la clase sigue sin abrirse a los 10 minutos, o si todos los que quedan llevan 5 errores seguidos.
- **Contraseña rechazada:** se prueba 3 veces, cada 10 segundos. Mientras tanto van los demás. A la tercera, la clase queda como no reservada.
- **Varias clases a la vez:** cada una va por su lado, hasta 8 al mismo tiempo.

## Los estados de una clase

```mermaid
stateDiagram-v2
    state "Programada" as P
    state "Reservada" as R
    state "En lista de espera" as E
    state "No reservada" as N
    [*] --> P: Programar o Reservar
    [*] --> R: plaza conseguida fuera de Prímer
    [*] --> E: en espera fuera de Prímer
    P --> R: AimHarder da la plaza
    P --> E: la clase está llena
    P --> N: AimHarder la rechaza, se anula o cambia de hora
    E --> R: se libera un sitio
    R --> N: se pierde la plaza
    E --> N: se pierde el sitio en la espera
    N --> P: Reintentar
    P --> [*]: Quitar
    N --> [*]: Quitar
    R --> [*]: Cancelar
    E --> [*]: Cancelar
```

Si una plaza que se consiguió fuera de Prímer desaparece de AimHarder, se quita de la lista sin avisar, porque lo normal es que la haya dejado el propio usuario.

## Qué hace el vigilante

```mermaid
flowchart TD
    A["Le toca leer"] --> B["Entra con cada usuario que no esté bloqueado,<br>primero el administrador"]
    B --> C{"¿AimHarder acepta<br>la contraseña?"}
    C -->|No| D["La web le pedirá que vuelva a entrar"]
    C -->|Sí| E["Lee hoy y los 15 días siguientes"]
    E --> F["El primero que lo consigue actualiza el horario de todos"]
    F --> G["Apunta las plazas nuevas de ese usuario"]
    G --> H{"¿Falta alguna que tenía?"}
    H -->|Sí| I["Pasa a no reservada y se le avisa"]
    H -->|No| J["Sigue con el siguiente usuario"]
    I --> J
    D --> J
    J --> K["Al final, avisa de las clases programadas<br>que se han anulado o han cambiado de hora"]
```

## Las respuestas de AimHarder

La tabla `answers` guarda, por usuario, lo que contesta AimHarder a cada reserva y cancelación, y cualquier error al entrar con una cuenta que ya existe en Prímer o al leer el horario. Sirve para estudiar respuestas nuevas y preparar la app para ellas.

- Si la misma respuesta se repite, solo se cuenta cuántas veces y cuándo fueron la primera y la última.
- El horario que llega bien no se guarda. De los accesos solo queda el tipo de error y su código, nunca la contraseña ni la sesión.
- No caduca. Se borra con la cuenta.

## Casos de uso

| Quién | Qué quiere | Qué pasa | Si algo va mal |
|---|---|---|---|
| Visitante | Entrar por primera vez | AimHarder comprueba su contraseña y se crea su cuenta | Se explica si la contraseña no vale o si AimHarder no responde |
| Visitante | Saber qué datos se guardan | Lo lee sin entrar | |
| Usuario | Ver el horario | Ve 15 días, con filtro por tipo y un punto de color en los días con clases suyas | Si aún no se ha leído, se le dice |
| Usuario | Programar una clase | Se reserva sola al abrirse | Si ya no existe, se le dice |
| Usuario | Reservar una clase ya abierta | Se pide al momento. Si está llena, entra en la lista de espera | Ve el motivo |
| Usuario | Reintentar o quitar una clase | Vuelve a la cola, o se borra | |
| Usuario | Cancelar una plaza | Se le pregunta y se cancela en AimHarder | Si es tarde, se le avisa de que pierde la clase y decide. Si falla, conserva la plaza |
| Usuario | Enterarse de un fallo | Al entrar ve una ventana con las clases sin plaza y el motivo, hasta que pulsa «Entendido» | |
| Usuario | Usar varias cuentas en el mismo móvil | Cambia de una a otra desde su perfil | Una página abierta con la cuenta anterior no actúa sobre la nueva |
| Usuario | Cambiar su nombre o borrar su cuenta | Se guarda, o se borran sus datos. Sus plazas de AimHarder no se cancelan | |
| Administrador | Reservar antes que nadie | Su petición va siempre primero | Tras 5 errores seguidos, o mientras se rechaza su contraseña, pasan los demás |
| Administrador | Ver y gestionar usuarios | Los bloquea, desbloquea o borra | No puede bloquearse ni borrarse a sí mismo |
| Administrador | Saber por qué falló algo | El registro de actividad guarda el motivo técnico de los últimos 30 días | |
| Prímer | Seguir tras un corte | Al arrancar, mira si las plazas pendientes ya existen antes de pedirlas | |

Cada caso tiene sus pruebas en `tests/functional`.
