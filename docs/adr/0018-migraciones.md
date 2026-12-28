# ADR-0018 — Migraciones de datos y creación de índices

- Estado: propuesto, pendiente de Uriel
- Fecha: 2026-12-28
- Evidencia: `packages/odeem-migrations/tests/test_migrations.py`, contra MongoDB 6 y 8, en replica set y en servidor
  suelto; coste con `benchmarks/migrations.py`

## Problema

Cambiar un modelo no cambia los documentos guardados. Si un campo obligatorio es nuevo o cambia de tipo, los antiguos
dejan de poder leerse. Hoy se arregla con un script, y lo difícil queda sin resolver: qué pasa si se corta a la mitad,
si se lanza dos veces, si la aplicación escribe a la vez o si se borra algo que aún no se había copiado.

Un campo nuevo con valor por defecto no necesita migración.

## Decisión

Un paquete aparte, `odeem-migrations`. El núcleo no lo importa, y nada se ejecuta solo.

```python
MIGRATIONS = [
    Migration("0001_price_cents", Update(
        "products",
        pending={"price_cents": {"$exists": False}},
        set={"price_cents": {"$multiply": ["$price", 100]}},
    )),
    Migration("0002_drop_price", DropField("products", "price", requires={"price_cents": {"$exists": True}})),
]

async with db:
    await inspect_migrations(MIGRATIONS)                    # sólo lee
    await migrate(MIGRATIONS, confirm=["0002_drop_price"])
    await create_indexes(await Product.inspect_indexes())
```

### Reanudar: cada paso declara qué le falta

`pending` es un filtro con los documentos pendientes, y un documento ya cambiado deja de cumplirlo. Reanudar es volver a
ejecutar: no hay posición guardada que pueda desfasarse, ni hacen falta transacciones, así que funciona en un servidor
suelto. El mismo filtro da el dry-run: `inspect_migrations()` cuenta lo pendiente.

La regla se comprueba, porque repetir `price * 100` corrompería los datos:

- `Update` pregunta antes a MongoDB si algún documento seguiría pendiente. Si es así, falla sin escribir nada.
- `Transform` lo comprueba con el primer documento antes de escribir, y después de cada lote.

### Pasos

| Paso | Qué hace |
| --- | --- |
| `Update` | Calcula campos dentro de MongoDB. Es el más rápido |
| `Transform` | Calcula campos con una función de Python, que sólo ve y escribe los que declara. Si uno cambia entre la lectura y la escritura, vuelve a leer el documento |
| `DropField` | Borra un campo. Con `requires`, falla antes que perder un valor sin copiar |
| `DropIndex` | Borra un índice, si el nombre sigue teniendo las claves esperadas |

Los pasos usan nombres de MongoDB y no modelos: una migración debe significar lo mismo cuando el modelo cambie. Sus
filtros los escribe quien programa; nunca deben salir de una entrada externa.

### Ejecutar

- **Orden:** el de la lista, que está en el código. No se buscan archivos. Una migración nueva va al final; si se
  intercala, o la base tiene otras más nuevas, falla. Las antiguas se pueden borrar de la lista.
- **Historial:** en `odeem_migrations`. Editar una ya terminada es un error. De una función sólo se comprueba el nombre.
- **Bloqueo:** un solo proceso por base, con el reloj del servidor. Se renueva solo y caduca al minuto si el proceso
  muere. Si dos llegaran a coincidir, `Transform` no pisa lo que el otro escribió.
- **Confirmación:** lo que borra datos o índices exige nombrar su migración en `confirm`. Si falta, no se ejecuta nada.
- **Durabilidad:** se escribe con `majority`, para que un cambio de primario no deje como terminado algo perdido.

### Revertir: no hay `down`

Deshacer es escribir otra migración. Un `down` no recupera lo borrado y casi nunca se prueba, así que promete algo que no
cumple. La vuelta atrás está en el orden: primero se añade el campo nuevo, y el antiguo se borra en otra migración,
cuando ya nadie lo usa. Mientras tanto se puede volver al código anterior.

### Índices: fuera del historial

Los índices ya se declaran en el modelo. Repetirlos en una migración daría dos fuentes para lo mismo. `create_indexes()`
recibe el plan de `inspect_indexes()` ([ADR-0006](0006-indices-declarados-e-inspeccion.md)) y sólo crea los ausentes:

- Nunca cambia ni borra. Si uno difiere del declarado, falla antes de crear ninguno.
- Se llama después de migrar, porque un índice único puede necesitar los datos ya corregidos.
- Si hay duplicados, el error nombra la colección y los campos, pero no el valor.
- Para cambiar uno sin quedarse sin él: declararlo con otro nombre, crearlo y borrar el antiguo con `DropIndex`. No
  sirve si sólo cambia el TTL, porque MongoDB no admite los dos a la vez.

MongoDB atiende lecturas y escrituras durante casi toda la construcción, y
[bloquea la colección al principio y al final](https://www.mongodb.com/docs/manual/core/index-creation/).

## Alternativas

- **Guardar la última posición:** si el proceso muere entre escribir un lote y guardarla, el lote se repite. Evitarlo
  exige transacciones.
- **Toda la migración en una transacción:** MongoDB las limita a un minuto por defecto y no existen en un servidor suelto.
- **Generar migraciones comparando modelos:** no se distingue un renombre de borrar un campo y crear otro.
- **Migrar al leer:** cada lectura pagaría el coste, y los filtros e índices no verían el valor nuevo.
- **Ejecutar funciones libres:** serviría para cambios entre colecciones, pero no se puede saber qué les falta. Se
  estudiará si aparece un caso real.

## Rendimiento

50 000 documentos de 1 KB en MongoDB 8 local, mediana de 3 repeticiones:

| Caso | Segundos |
| --- | --- |
| `update_many` de PyMongo | 0,52 |
| `Update` | 0,60 |
| `find` + `bulk_write` de PyMongo, sin comprobar nada | 1,71 |
| `Transform` | 3,07 |

- `Update` añade la lectura previa que comprueba la regla.
- `Transform` cuesta 1,8 veces más. Casi todo es la condición que evita pisar un cambio concurrente: MongoDB pasa de unos
  28 a 52 µs por documento. Con condiciones campo a campo baja a 47, pero confundiría `null` con ausente y un valor con
  una lista que lo contiene, así que no compensa.
- Sin nada pendiente, `migrate()` es una sola lectura: 0,9 ms.
- Quien no instale el paquete no paga nada: el núcleo no cambia.

## Consecuencias

- Un valor no se puede transformar en su sitio sin una marca, como un campo de versión. Lo normal es escribir en otro
  campo.
- `pending` recorre la colección si ningún índice lo cubre: una vez al contar, dos en `Update` y una en `Transform`.
- Lo que el código antiguo escriba después de terminar no se migra. Hay que desplegar antes el código que escribe ambos
  formatos, o repetir el paso en la migración que borra el campo antiguo.
- No se sube `Revision()` ni se cambia `UpdatedAt()`.
- No hay línea de comandos: se llama desde un script de despliegue.
