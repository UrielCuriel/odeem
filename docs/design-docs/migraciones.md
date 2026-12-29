---
title: Migraciones de datos y seeds
description: Migraciones de datos y seeds, en el paquete odeem-migrations
author: Claude, para Uriel
created: 2026-12-28
updated: 2026-12-29
status: In Review
tags:
  - migraciones
---

# Migraciones de datos y seeds

- Estado: migraciones aceptadas por Uriel (2026-12-28). Los seeds los pidió después (2026-12-29); su diseño está
  pendiente de su aprobación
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
- **Historial:** en la colección `odeem_migrations`. La firma cubre los pasos, `requires` y `down`, y se guarda al empezar.
  Seguir o revertir una editada es un error, salvo que se acepte por su nombre con `--accept-edit`. De una función sólo se
  comprueba el nombre: comparar su código daría falsos avisos al cambiar de versión de Python.
- **Bloqueo:** un proceso por base, con el reloj del servidor. Se renueva solo y caduca al minuto si el proceso muere. Cada
  bloqueo tiene un número mayor que el anterior, y el historial rechaza al que llega con uno viejo. Un proceso que se queda
  parado comprueba su plazo antes de cada escritura.
- **Lo que el bloqueo no evita:** una orden ya enviada a MongoDB puede terminar después de perderlo. Dos procesos que
  apliquen lo mismo no se estorban, porque cada documento comprueba `pending`. Aplicar y revertir a la vez sí se mezclarían.
- **Aplicación en marcha:** con `revision="revision"`, cada paso sube `Revision()`, y un `save()` de lo leído antes falla en vez
  de pisar el cambio. El borrador lo escribe si el modelo la tiene. No protege de quien no comprueba la revisión.
- **Durabilidad:** se escribe con `majority`, para que un cambio de primario no deje como aplicado algo perdido.

### Índices

Siguen declarados en el modelo. `indexes --create` crea los que faltan según
[ADR-0006](../adr/0006-indices-declarados-e-inspeccion.md), y nunca cambia ni borra. Se ejecuta después de migrar, porque uno
único puede necesitar los datos ya corregidos. MongoDB
[bloquea la colección sólo al principio y al final](https://www.mongodb.com/docs/manual/core/index-creation/).

### Seeds: aparte de las migraciones

Una migración cambia lo que ya está guardado. Un seed añade datos que deben existir, como los roles o unos ejemplos para
desarrollar. Comparten paquete, conexión y bloqueo, y nada más: `up` nunca ejecuta seeds, ni `seed` migraciones.

```python
# seeds/roles.py
environments = []        # en todas partes; ["dev", "test"] sólo ahí
seeds = [Seed(Role, [Role(id="admin", name="Administrator")])]
```

| | Migración | Seed |
| --- | --- | --- |
| Carpeta y comando | `migrations/`, `up` y `down` | `seeds/`, `seed` |
| Repetición | Una vez por base, con historial | Las que hagan falta, sin historial |
| Modelos | No los usa | Usa los actuales y valida con ellos |
| Vuelta atrás | `down` | Nunca borra |

- **Entornos:** un seed de `dev` sólo se ejecuta con `--env dev`. Sin `--env`, el comando avisa de los que omite. Así los
  datos de ejemplo no llegan a producción por descuido.
- **Si el documento ya existe**, se deja como está, porque alguien pudo cambiarlo. Con `update=True` recibe los campos que
  da el seed y conserva el resto; la revisión y las fechas las sigue llevando Odeem.
- **Identidad:** el `id`, o los campos de `key` si el `id` es generado. Sin una identidad estable el seed falla, porque
  cada ejecución duplicaría los datos.
- **Índice único:** los campos de `key` deben tenerlo en la base, y se comprueba al empezar. El bloqueo no frena a la
  aplicación, que podría añadir el mismo documento a la vez.
- Se validan los documentos de todos los seeds antes de escribir ninguno. Si MongoDB rechaza alguno, los demás quedan y
  repetir el comando continúa.

## Alternativas

- **Una lista ordenada en el código:** fue la primera versión, y Uriel la rechazó. Obligaba a aplicar todo en orden y a
  escribir un script.
- **Guardar la última posición:** si el proceso muere entre escribir un lote y guardarla, el lote se repite.
- **Aplicar lo generado sin revisarlo:** un renombre y un borrado con un alta se ven igual al comparar modelos.
- **Seeds como un paso más de las migraciones:** se ejecutarían una sola vez, en todos los entornos, y una migración antigua
  dependería de los modelos actuales.
- **Guardar qué seeds se ejecutaron:** no diría si los datos siguen ahí. Se mira la base.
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
- Un seed de 10 000 documentos tarda 0,14 s en añadirlos, frente a 0,03 s de `insert_many` sin validar, y 0,10 s cuando ya
  existen. Actualizarlos todos tarda 0,74 s desde MongoDB 8, y 12,8 s en MongoDB 6, donde `save_many()` los envía de uno
  en uno.
- Subir la revisión no se nota: 0,51 s en `Update` con y sin ella, y 3,06 frente a 2,98 en `Transform`.
- Sin nada pendiente, `migrate()` es una sola lectura: 0,4 ms.
- Quien no instale el paquete no paga nada: el núcleo no cambia.

## Consecuencias

- `models.json` se guarda en el repositorio. Si dos ramas cambian modelos, Git puede pedir resolverlo.
- Las restricciones nuevas, como una longitud máxima, no aparecen en el borrador. Las detecta `check`.
- `AddField`, `Rename` y `DropField` no entran en listas: ahí se usa `Transform`.
- Lo que el código antiguo escriba después no se migra. Se puede ver con `check`.
- Una migración no conoce los modelos: sólo sube `Revision()` si se le da el campo. Nunca cambia `UpdatedAt()`.
- Con varios modelos en una colección ([su design doc](herencia-en-una-coleccion.md)), `check` valida cada documento con el
  modelo de su tipo, y el borrador limita los pasos a los tipos que cambian. Cada `Seed` es de un solo tipo.
- Hace falta `odeem` 0.1.0a3, que trae `Kind()` y `save_many()`.
- Quitar un documento de un seed no lo borra de la base.
