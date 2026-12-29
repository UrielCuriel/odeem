# ADR-0018 — Migraciones de datos

- Estado: propuesto, pendiente de Uriel. Uriel rechazó la primera versión (2026-12-28), por simplista y difícil de
  aplicar de forma independiente
- Fecha: 2026-12-29
- Evidencia: `packages/odeem-migrations/tests/`, contra MongoDB 6 y 8, en replica set y en servidor suelto; coste con
  `benchmarks/migrations.py`

## Problema

Cambiar un modelo no cambia los documentos guardados. Si un campo obligatorio es nuevo o cambia de tipo, los antiguos
dejan de poder leerse. Hace falta saber cuáles son, escribir el cambio, aplicarlo sin depender del resto de la aplicación
y poder pararlo, continuarlo o deshacerlo.

## Decisión

Un paquete aparte, `odeem-migrations`, con un comando de terminal. El núcleo no lo importa y nada se ejecuta solo.

```bash
odeem-migrations check                              # qué documentos no puede leer el modelo, y por qué
odeem-migrations new price_in_cents --from-models   # borrador con lo que cambió en los modelos
odeem-migrations up 0002_price_in_cents --dry-run   # qué cambiaría
odeem-migrations up 0002_price_in_cents             # aplica sólo ésa; sin nombre, todas
odeem-migrations down 0002_price_in_cents           # revierte sólo ésa
```

```python
# migrations/0002_price_in_cents.py
from odeem_migrations import Update

requires = []
up = [Update("products", pending={"price": {"$type": "double"}},
             set={"price": {"$toInt": {"$round": {"$multiply": ["$price", 100]}}}})]
down = [Update("products", pending={"price": {"$type": "int"}},
               set={"price": {"$divide": [{"$toDouble": "$price"}, 100]}})]
```

### Cada migración es independiente

- Es un archivo, y su nombre es su identificador. No importa los modelos: debe significar lo mismo cuando cambien.
- Se aplica o se revierte sola, sin importar en qué orden se aplicaron las demás. Sólo la limita `requires`: al aplicarla
  se aplican antes las que necesita, y no se revierte una que otra aplicada necesita.
- Dos ramas pueden añadir migraciones a la vez. No hay una cadena única que rehacer al fusionarlas.
- Lo que hace el comando existe también como función, para usarlo desde un script o una prueba.

### Partir de los modelos

- `check` valida lo guardado con los modelos actuales, y cuenta los problemas por campo y tipo de error, sin mostrar
  valores. También sirve para comprobar que una migración terminó bien.
- `new --from-models` compara los modelos con `migrations/models.json`, que describe cómo eran, y escribe los pasos.
  Sólo cuenta lo que los documentos antiguos necesitan.
- No adivina. Lo que sólo sabe una persona queda como `TODO`, y el archivo no se carga hasta decidirlo. Un posible renombre
  se avisa en un comentario. Lo que borra datos va en un segundo archivo.

### Pasos

| Paso | Qué hace | Se deshace solo |
| --- | --- | --- |
| `AddField` | Da valor a los documentos que no tienen el campo | Sí |
| `Rename` | Renombra. Falla si un documento tiene los dos nombres | Sí |
| `Update` | Calcula campos dentro de MongoDB | |
| `Transform` | Calcula campos con una función de Python, sin pisar cambios simultáneos | |
| `Run` | Ejecuta código propio, por ejemplo entre colecciones | |
| `DropField`, `DropIndex` | Borran un campo o un índice | |

### Parar y continuar

Cada paso sabe qué documentos le faltan. En `Update` y `Transform` lo dice `pending`, un filtro que un documento ya
cambiado deja de cumplir. Continuar es repetir el comando: no hay posición guardada que se desfase, ni hacen falta
transacciones. Vale igual para `up` y para `down`.

La regla se comprueba, porque repetir `price * 100` corrompería los datos. `Update` lo pregunta a MongoDB antes de escribir
nada. `Transform` lo comprueba con el primer documento, y después de cada lote. `Run` debe dejar su cuenta en cero.

### Revertir

`down` tiene los pasos que deshacen la migración, con las mismas garantías. `AddField` y `Rename` no lo necesitan. Sin
`down`, revertir es un error. Lo borrado no se recupera, y la guía explica cómo desplegar sin borrar hasta el final.

### Seguridad

- **Confirmación:** lo que borra datos o índices, también al revertir, exige `--confirm` con el nombre de la migración.
- **Historial:** en la colección `odeem_migrations`. Editar los pasos de una ya aplicada es un error. De una función sólo
  se comprueba el nombre.
- **Bloqueo:** un proceso por base, con el reloj del servidor. Se renueva solo y caduca al minuto si el proceso muere.
- **Durabilidad:** se escribe con `majority`, para que un cambio de primario no deje como aplicado algo perdido.

### Índices

Siguen declarados en el modelo. `indexes --create` crea los que faltan según
[ADR-0006](0006-indices-declarados-e-inspeccion.md), y nunca cambia ni borra. Se ejecuta después de migrar, porque uno
único puede necesitar los datos ya corregidos. MongoDB
[bloquea la colección sólo al principio y al final](https://www.mongodb.com/docs/manual/core/index-creation/).

## Alternativas

- **Una lista ordenada en el código:** fue la primera versión. Obligaba a aplicar todo en orden y a escribir un script.
- **Guardar la última posición:** si el proceso muere entre escribir un lote y guardarla, el lote se repite.
- **Aplicar lo generado sin revisarlo:** un renombre y un borrado con un alta se ven igual al comparar modelos.
- **Migrar al leer:** cada lectura pagaría el coste, y los filtros e índices no verían el valor nuevo.

## Rendimiento

50 000 documentos de 1 KB en MongoDB 8 local, mediana de 3 repeticiones:

| Caso | Segundos |
| --- | --- |
| `update_many` de PyMongo | 0,53 |
| `Update` | 0,58 |
| `find` + `bulk_write` de PyMongo, sin comprobar nada | 1,51 |
| `Transform` | 2,83 |
| `check`, leyendo y validando todo | 0,47 |

- `Transform` cuesta 1,9 veces más. Casi todo es la condición que evita pisar un cambio simultáneo: MongoDB pasa de unos
  28 a 52 µs por documento.
- Sin nada pendiente, `migrate()` es una sola lectura: 0,4 ms.
- Quien no instale el paquete no paga nada: el núcleo no cambia.

## Consecuencias

- `models.json` se guarda en el repositorio. Si dos ramas cambian modelos, Git puede pedir resolverlo.
- Las restricciones nuevas, como una longitud máxima, no aparecen en el borrador. Las detecta `check`.
- `AddField`, `Rename` y `DropField` no entran en listas: ahí se usa `Transform`.
- Lo que el código antiguo escriba después no se migra. Se puede ver con `check`.
- No se sube `Revision()` ni se cambia `UpdatedAt()`.
