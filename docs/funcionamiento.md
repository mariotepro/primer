# Cómo funciona Prímer

Prímer reserva clases en AimHarder en cuanto se abren, tres días antes de la hora de la clase.

## Las piezas

La app es un solo programa con cuatro partes que trabajan a la vez: la web, el reservador, el vigilante y el mensajero. Comparten una base de datos.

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
        D --> M["<b>Mensajero</b><br>push.py"]
    end
    M --> S[["Servicios de avisos<br>de los navegadores"]]
    S --> U
    C <--> H[["AimHarder"]]
```

| Pieza | Qué hace | Cuándo |
|---|---|---|
| Web | Enseña el horario y las clases, guarda lo que se pide y cancela plazas | Cuando alguien la usa |
| Reservador | Pide las plazas | Mira cada segundo si hay alguna clase a punto de abrirse |
| Vigilante | Lee el horario de los próximos días y las plazas de cada usuario, con su propia cuenta | A todos, cada 30 minutos de 6:30 a 21:00 y al arrancar. Solo a quien haga falta, al entrar, tras reservar, tras cancelar y si abre el horario y todavía no se ha podido leer el suyo |
| Mensajero | Envía a los móviles los avisos que dejan los demás | Mira cada segundo si hay alguno |
| Cliente de AimHarder | Es lo único que habla con AimHarder. Comprueba que cada respuesta tenga lo esperado | Cuando lo usan las otras tres |
| Base de datos | Guarda usuarios, clases pedidas, horario y registro. Las contraseñas van cifradas | Siempre |

Si se para el reservador, el vigilante o el mensajero, la app se cierra y Docker la vuelve a arrancar. Lo pedido sigue guardado.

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
- **Varias clases a la vez:** cada una va por su lado, así que una que falla no retrasa a las demás.

## Los estados de una clase

```mermaid
stateDiagram-v2
    state "Programada" as P
    state "Reservada" as R
    state "En lista de espera" as E
    state "No reservada" as N
    [*] --> P: Programar, Reservar o clase fija
    [*] --> R: plaza conseguida fuera de Prímer
    [*] --> E: en espera fuera de Prímer
    P --> R: AimHarder da la plaza
    P --> E: la clase está llena
    P --> N: AimHarder la rechaza, se anula o cambia de hora
    E --> R: se libera un sitio
    R --> N: el box anula o mueve la clase, o no está claro
    E --> N: el box anula o mueve la clase, o no está claro
    N --> P: Reintentar
    P --> [*]: Quitar
    N --> [*]: Quitar
    R --> [*]: Cancelar, aquí o en AimHarder
    E --> [*]: Cancelar, aquí o en AimHarder
```

Al cancelar, Prímer vuelve a leer la clase en AimHarder, hasta 3 veces, y solo la da por cancelada si la plaza ya no está. Vale también si se pierde la respuesta a la cancelación. Si la plaza sigue ahí o no se puede leer, la clase se queda en la lista y se avisa.

Si al cancelar AimHarder ya no tiene la plaza, la petición se borra en lugar de quedar como «No reservada». Si AimHarder da un estado desconocido pero hay número de reserva, la plaza se conserva y se puede cancelar.

Si AimHarder enseña una clase sin la reserva que tenía el usuario, se quita también de Prímer, la haya reservado Prímer o no. No se puede saber si la ha cancelado él o el box, así que se le avisa para que lo compruebe, salvo que la haya cancelado en Prímer durante la última hora. Prímer lo ve en la siguiente lectura y no vuelve a pedir esa fecha, aunque la clase sea fija.

Queda como «No reservada», también con aviso, si el box anula la clase o la cambia de hora, si la clase deja de salir en el horario o si el estado de la reserva no está claro.

## Qué hace el vigilante

```mermaid
flowchart TD
    A["Le toca leer"] --> B["Entra con cada usuario al que le toca y no está bloqueado,<br>primero el administrador"]
    B --> C{"¿AimHarder acepta<br>la contraseña?"}
    C -->|No| D["La web le pedirá que vuelva a entrar"]
    C -->|Sí| E["Lee hoy y los 15 días siguientes"]
    E --> F["Guarda el horario de ese usuario"]
    F --> G["Apunta las plazas nuevas de ese usuario"]
    G --> H{"¿Falta alguna que tenía?"}
    H -->|"Sí, está cancelada"| M["Se quita de su lista y se le avisa"]
    M --> K
    H -->|"Sí, por otro motivo"| I["Pasa a no reservada y se le avisa"]
    H -->|No| K["Le avisa de sus clases programadas<br>que se han anulado o han cambiado de hora"]
    I --> K
    K --> L["Programa los días nuevos<br>de sus clases fijas"]
    L --> J["Sigue con el siguiente usuario"]
    D --> J
```

Cada usuario tiene su propio horario, porque AimHarder enseña unas clases u otras según la tarifa. Si no se puede leer el de alguien, se le sigue enseñando el último que se leyó con su cuenta, nunca el de otro. Si no tiene ninguno, se vuelve a intentar cada vez que abre el horario.

## Los avisos en el móvil

Cada usuario los activa en su perfil, en cada dispositivo. Usan Web Push: Prímer cifra el aviso para ese dispositivo y lo entrega al servicio de su navegador, que lo lleva. El código está en `push.py`, `static/notices.js` y `static/worker.js`.

En iPhone y iPad hace falta iOS 16.4 o posterior y abrir Prímer desde la pantalla de inicio.

| Cuándo | Título | A quién |
|---|---|---|
| Se reserva una clase programada o fija | Clase reservada | Su usuario |
| La clase programada estaba llena | Estás en la lista de espera | Su usuario |
| Pasa de la lista de espera a tener plaza | Ya tienes plaza | Su usuario |
| No se consigue la clase | No hemos podido reservar | Su usuario |
| La reserva se cancela en AimHarder | Se ha cancelado tu reserva | Su usuario |
| Desaparece su sitio en la lista de espera | Ya no estás en la lista de espera | Su usuario |
| El box anula o mueve la clase, o no está clara la reserva | Revisa tu clase | Su usuario |
| Faltan 4 días o menos para una clase fija que no está en el horario | Tu clase fija no está en el horario | Su usuario |
| AimHarder contesta que hay una penalización | Tienes una penalización en AimHarder | Su usuario |
| AimHarder rechaza la contraseña guardada | Prímer no puede entrar en tu cuenta | Su usuario |
| Alguien entra por primera vez | Hay un usuario nuevo | Administrador |
| No se llega a AimHarder con ninguna cuenta en dos lecturas seguidas de todos | Prímer no puede conectar con AimHarder | Administrador |

- **Lo que hace el usuario en Prímer no se avisa:** ni lo que pasa en el minuto siguiente a pulsar «Reservar» o «Programar», ni las clases que cancela en Prímer.
- **No retrasan las reservas:** quien tiene algo que avisar solo lo anota en la tabla `notices`. Si no se puede anotar, sigue.
- **Si el servicio falla:** se repite cada minuto durante 12 horas. Un aviso también espera si se corta la app, y si se cortó justo al enviarlo puede llegar dos veces: el segundo ocupa el sitio del primero.
- **Si el dispositivo ya no existe:** se borra.
- **Sin clase fija:** solo se avisa si falta en dos lecturas seguidas, porque una respuesta vacía puede ser un fallo. Si la clase existía y el box la anula, se avisa como «Revisa tu clase».
- **Contraseña rechazada:** se avisa una vez. Si la app se reinicia y sigue sin valer, otra.
- **Cuando acaba la sesión:** se borra el dispositivo y dejan de llegar. Si el usuario vuelve a entrar en ese navegador, la página los activa otra vez, porque el navegador recuerda que los quería.
- **Varias cuentas en un dispositivo:** el aviso empieza por el nombre de la cuenta.
- **No hay garantía de entrega:** depende del servicio y de los ajustes del móvil. La ventana al entrar sigue saliendo.

La clave que los firma la crea la app y se guarda cifrada en la tabla `secrets`. Si se pierde, los dispositivos se borran y cada navegador se apunta de nuevo al abrir la app.

## Las clases fijas

Una clase fija es la que alguien quiere todas las semanas, por ejemplo el WOD de los martes a las 7:30. Se reconoce por el día de la semana, la hora y el tipo, no por el número de AimHarder, que el box puede cambiar. El código está en `weekly.py`.

- **Semana tipo:** para cada día de la semana se enseña, de las fechas que ya están en el horario del usuario, la que tiene más clases. Así no sale un festivo. Si empatan, la última.
- **Programar:** el vigilante programa cada fecha en cuanto aparece en el horario, unos 15 días antes. Desde ahí es una clase programada como las demás, con su mismo turno: primero el administrador y luego por orden de petición.
- **Una sola vez:** cada fecha se programa una vez, y queda anotada en la tabla `planned`. Si el usuario la quita o cancela la plaza, no se vuelve a pedir. Las demás semanas siguen.
- **Clases ya abiertas:** no se reservan solas al fijar, porque sería inmediato y anular podría costar una penalización. Se empieza por la primera que no se haya abierto.
- **Festivos y cambios:** si ese día no hay una clase del mismo tipo a la misma hora, no se programa otra. «Mis clases» lo dice. Si aparece más tarde, se programa.
- **Si el box la quita cuando ya está programada:** se intenta igual a su hora y, si AimHarder no la da, se avisa como con cualquier otra.
- **Dejar de quererla:** se borran sus fechas programadas. Las plazas que ya tiene no se cancelan, y se le dice.

## Sesiones y límites

Cada vez que alguien entra se abre una sesión. La base de datos guarda un resumen de su código, no el código, así que una copia de la base de datos no sirve para entrar.

| La sesión se cierra | Cuáles |
|---|---|
| Al pulsar «Cerrar sesión» | La de ese dispositivo |
| Al entrar con una contraseña distinta de la guardada | Todas las anteriores de esa cuenta |
| Al pulsar «Cerrar mis otras sesiones» en el perfil | Todas las de esa cuenta menos la que se está usando |
| Al bloquear o borrar la cuenta | Todas las de esa cuenta |
| A los 90 días sin usarla, o al año de abrirla | Esa |

Las sesiones abiertas antes de la versión 1.18 siguen valiendo: la primera vez que se usan, se cambian por una de estas. Las que no se usen antes del 1 de febrero de 2027 se cierran.

La cookie se llama `__Host-primer`. Hasta la versión 1.18 se llamaba `session`; quien la tenga recibe la nueva sin volver a entrar.

### Registro de accesos

La tabla `accesses` guarda 30 días, y como mucho 10.000 anotaciones, quién entra, los intentos fallidos y lo que hace el administrador con los usuarios, con la dirección de internet. El administrador lo ve en el registro de actividad. De las cuentas que no están en Prímer no se guarda nada.

### Lo que se le dice al navegador

Cada respuesta lleva cabeceras para que el navegador solo cargue lo que viene de Prímer, use siempre HTTPS, no abra la app dentro de otra web y no guarde copia de las páginas.

### Límites

Para que nadie deje a los demás sin la app:

| Límite | Cuánto |
|---|---|
| Intentos de entrar en una cuenta | 10 cada 15 minutos |
| Intentos de entrar desde una dirección de internet | 30 cada 15 minutos |
| Clases pedidas por un usuario | 100 cada 15 minutos, y 30 programadas a la vez |
| Clases fijas de un usuario | 14 |
| Cancelaciones de un usuario | 30 cada 15 minutos |
| Veces que un usuario activa los avisos | 30 cada 15 minutos |
| Dispositivos de un usuario que reciben cada aviso | Los 10 que han entrado los últimos |
| Personas esperando a AimHarder desde la web | 4 a la vez. Las demás páginas siguen funcionando |
| Tamaño de lo que se envía a la web | 64 KB |

No hay un máximo de sesiones por cuenta. Duran tanto porque Prímer se usa a diario en el móvil y entrar a menudo solo serviría para escribir más veces la contraseña.

Quien falle 10 veces con el correo de otra persona le impide entrar durante 15 minutos. Es a propósito: las sesiones que ya tiene abiertas y sus reservas siguen funcionando.

Los intentos se cuentan en memoria y se olvidan al reiniciar. La dirección es la que anota el proxy; si no es de internet, su límite no se aplica, porque sería el mismo para todos.

## Seguridad

### Quién puede ver y cambiar cada dato

| Dato | Su usuario | Administrador | Los demás |
|---|---|---|---|
| Correo | Lo ve | Lo ve | No |
| Nombre | Lo ve y lo cambia | Lo ve | No |
| Contraseña | La cambia al entrar con otra. No la ve | No la ve | No |
| Clases pedidas y plazas | Las ve y las cambia | Las ve | No |
| Clases fijas | Las ve y las cambia | Solo ve las fechas programadas | No |
| Sesiones | Las cierra | Las cierra al bloquear la cuenta | No |
| Registro de actividad y accesos | No | Lo ve | No |
| Dispositivos con avisos | Los activa y los desactiva | No | No |
| Horario de su tarifa | Lo ve | No | No |

El servidor lo comprueba en cada petición. Quien no ha entrado solo ve la entrada y «Datos que guardamos».

### Qué se comprueba de lo que llega

| Dato | Regla |
|---|---|
| Correo y contraseña | Los comprueba AimHarder. Del correo se quitan los espacios de los lados y las mayúsculas |
| Nombre | Se recorta a 40 letras |
| Clase y día | Un número y una fecha que estén en su horario guardado y no hayan empezado |
| Clase fija | Un día, una hora y un tipo que estén en su semana tipo |
| Dispositivo para los avisos | Una dirección HTTPS de los servicios de Google, Apple, Mozilla o Microsoft, para que nadie use Prímer para llamar a otro sitio, y dos claves válidas |
| Tipos del filtro | Se ignoran los que no están en su horario |
| Cualquier formulario | Lleva un código que solo conoce la página de esa sesión |

### Claves y cifrado

| Qué protege | Cómo | Dónde está la clave |
|---|---|---|
| Contraseñas de AimHarder | Fernet: AES-128-CBC y HMAC-SHA256 | `PRIMER_KEY` |
| Firma de la cookie | HMAC-SHA1, el de Flask. No basta para entrar: hace falta además el código de sesión | Sale de `PRIMER_KEY` |
| Avisos | Web Push: AES-128-GCM con claves de cada dispositivo. El servicio que los lleva no puede leerlos | En el dispositivo |
| Firma de los avisos | ECDSA P-256 | La crea la app. Cifrada en la base de datos con `PRIMER_KEY` |
| Códigos de sesión | 256 bits al azar. Se guarda su SHA-256 | No tienen |

- La contraseña se guarda de forma que se pueda descifrar, porque Prímer la necesita para entrar en AimHarder.
- `PRIMER_KEY` solo la tiene quien administra el servidor. Se guarda fuera del repositorio y aparte de las copias de seguridad.
- Se cambia si alguien ha podido verla o si deja de administrar el servidor quien la conocía. El README explica cómo.

### Qué se registra

| Registro | Qué contiene | Cuánto dura |
|---|---|---|
| Actividad (`log`) | Intentos de reservar y de leer el horario | 30 días |
| Accesos (`accesses`) | Entradas, fallos y lo que hace el administrador | 30 días, 10.000 como mucho |
| Pasos (`steps`) | Lo que hace el usuario con sus clases, lo que se envía a AimHarder y lo que contesta, por orden | 30 días, 20.000 como mucho |
| Respuestas (`answers`) | Lo que contesta AimHarder | Hasta borrar la cuenta |
| Mensajes del contenedor | Avisos y errores técnicos, con el número de usuario y sin su correo | Lo que guarde Docker |

Ninguno lleva contraseñas ni códigos de sesión. Las horas son las de España, sin indicar la zona.

### Cuándo se actualizan las dependencias

GitHub avisa cuando una tiene un fallo conocido. Si es grave y afecta a Prímer, se actualiza en 7 días; si no, en 30. Las versiones y su huella están en `requirements.txt`.

## Las respuestas de AimHarder

La tabla `answers` guarda, por usuario, lo que contesta AimHarder a cada reserva y cancelación, y cualquier error al entrar con una cuenta que ya existe en Prímer o al leer el horario. Sirve para estudiar respuestas nuevas y preparar la app para ellas.

- Si la misma respuesta se repite, solo se cuenta cuántas veces y cuándo fueron la primera y la última.
- El horario que llega bien no se guarda. De los accesos solo queda el tipo de error y su código, nunca la contraseña ni la sesión.
- No caduca. Se borra con la cuenta.

## La barra y los avisos de la pantalla

Las tres páginas de las clases están en una barra abajo: «Clases fijas», «Horario» y «Mis clases». El navegador recuerda, mientras la app está abierta, el día y la altura de cada una (`static/tabs.js`). El resto de páginas sigue en el menú del círculo de perfil: enseñan primero lo principal, y lo que se usa poco o hay que explicar se abre al pulsar su fila. El registro de actividad enseña una parte cada vez: reservas, horario o accesos.

Los avisos de lo que se acaba de hacer salen justo encima de la barra y se quedan hasta que el usuario los cierra o hace otra cosa (`static/toast.js`). Las preguntas y la ventana de los fallos salen en el mismo sitio, pero hay que contestarlas. En la página de entrada no hay barra, y los avisos salen encima del formulario.

El botón «Deshacer» solo sale si todo quedaría igual que antes:

- **Al quitar una clase:** no sale si había fallado o si esperaba a que acabase una penalización, porque volver a pedirla la intentaría en ese momento.
- **Al fijar una clase:** no sale si el usuario ya había pedido alguna de esas fechas, porque también se borraría.
- **Al quitar una clase fija:** no sale si alguna de sus fechas se había quitado antes o había fallado, porque se volvería a pedir.
- **Al reservar o cancelar una plaza:** nunca sale. Cancelar pregunta antes.

## Averiguar qué ha pasado con una clase

La tabla `steps` guarda en orden todo lo que pasa con las clases de cada usuario:

| `source` | Qué es |
|---|---|
| `user` | El botón que ha pulsado, la clase y cómo estaba antes, el código de la respuesta y lo que se le ha dicho |
| `aimharder` | Lo que se ha enviado y lo que ha contestado, y cómo aparecía la clase antes y después de cancelar |
| `primer` | Las plazas que el vigilante da por perdidas y cómo aparecía la clase en ese momento. También los avisos enviados al móvil, con el código de la respuesta |

Se lee con la base abierta en modo lectura, por ejemplo: `SELECT happened_at, source, action, detail FROM steps WHERE username = ? ORDER BY id`. No lleva contraseñas ni códigos de sesión.

Una página caducada o de otra sesión se rechaza antes de saber de quién es, así que solo queda en los mensajes del contenedor.

## Casos de uso

| Quién | Qué quiere | Qué pasa | Si algo va mal |
|---|---|---|---|
| Visitante | Entrar por primera vez | AimHarder comprueba su contraseña y se crea su cuenta | Se explica si la contraseña no vale o si AimHarder no responde |
| Visitante | Saber qué datos se guardan | Lo lee sin entrar | |
| Usuario | Ver el horario | Ve las clases de su tarifa en 15 días, con filtro por tipo y una marca en los días con clases suyas, con un color y una forma por estado. Cada clase dice cuántas plazas quedan o, si no se ha abierto, cuándo se abre | Si aún no se ha leído, se le dice y se vuelve a intentar |
| Usuario | Programar una clase | Se reserva sola al abrirse | Si ya no existe, se le dice |
| Usuario | Deshacer lo que acaba de hacer | Al programar, fijar o quitar una clase, el aviso tiene un botón «Deshacer» | Si la clase ya se ha reservado, se le dice que la cancele |
| Usuario | Tener una clase todas las semanas | La fija una vez y se reserva sola cada semana | Si un día no la hay, sale en «Mis clases». Si no se consigue plaza, se avisa como siempre |
| Usuario | Quitar una clase fija | Elige entre quitar solo esa fecha o todas las semanas | Si ya tiene plaza, se le dice que no se ha cancelado |
| Usuario | Reservar una clase ya abierta | Se pide al momento. Si está llena, entra en la lista de espera | Ve el motivo |
| Usuario | Reintentar o quitar una clase | Vuelve a la cola, o se borra | |
| Usuario | Cancelar una plaza | Se le pregunta, se cancela en AimHarder y se comprueba que la plaza ha desaparecido | Si es tarde, se le avisa de que pierde la clase y decide. Si falla o no se puede comprobar, la clase sigue en su lista y se le dice. Si AimHarder ya no la tenía a su nombre, se quita de sus clases y se le dice qué otras le quedan ese día |
| Usuario | Enterarse de un fallo | Al entrar ve una ventana con las clases sin plaza y el motivo, hasta que pulsa «Entendido» | Si la reserva se ha cancelado en AimHarder, se le dice que no se sabe si ha sido él o el box |
| Usuario | Recibir avisos en el móvil | Los activa en su perfil y llega uno de prueba | Si el móvil no puede o no deja, se le dice qué hacer |
| Usuario | Usar varias cuentas en el mismo móvil | Cambia de una a otra desde su perfil | Una página abierta con la cuenta anterior no actúa sobre la nueva |
| Usuario | Dar a Prímer su contraseña nueva de AimHarder | La escribe en su perfil y se guarda si AimHarder la acepta | Si no la acepta, sigue la anterior y se le pide otra vez |
| Usuario | Cerrar la sesión de un dispositivo perdido | Desde su perfil, cierra todas menos la que usa | |
| Usuario | Cambiar su nombre o borrar su cuenta | Se guarda, o se borran sus datos. Sus plazas de AimHarder no se cancelan | |
| Administrador | Reservar antes que nadie | Su petición va siempre primero | Tras 5 errores seguidos, o mientras se rechaza su contraseña, pasan los demás |
| Administrador | Saber que hay un usuario nuevo o que AimHarder no responde | Recibe un aviso en el móvil, si los ha activado | Si es el servidor el que no tiene internet, el aviso llega cuando vuelva |
| Administrador | Ver y gestionar usuarios | Los bloquea, desbloquea o borra | No puede bloquearse ni borrarse a sí mismo |
| Administrador | Saber por qué falló algo | El registro de actividad guarda el motivo técnico de los últimos 30 días | |
| Administrador | Saber quién entra o lo intenta | El registro de actividad tiene los accesos de los últimos 30 días | Si no se puede anotar, se entra igual |
| Prímer | Seguir tras un corte | Al arrancar, mira si las plazas pendientes ya existen antes de pedirlas | |

Cada caso tiene sus pruebas en `tests/functional`.
