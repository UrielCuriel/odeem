# Publicar una versión

Cada carpeta de `packages/` es un paquete con su propia versión, changelog y etiqueta de git. Se publican por
separado, y `odeem` siempre antes que los que dependen de él.

Publicar es definitivo: PyPI no permite reemplazar una versión. Nada se publica sin que el
mantenedor fusione el pull request de release y apruebe el entorno `pypi`.

## Una sola vez

1. En GitHub, crear los entornos `testpypi` y `pypi` (Settings → Environments). En `pypi`, activar *Required
   reviewers* con el mantenedor. **Sin ese paso no hay aprobación manual:** GitHub crea el entorno sin
   protección la primera vez que se usa.
2. En [PyPI](https://pypi.org/manage/account/publishing/) y en
   [TestPyPI](https://test.pypi.org/manage/account/publishing/), registrar un *pending publisher* por cada
   paquete: proyecto con el nombre del paquete, propietario `UrielCuriel`, repositorio `odeem`, workflow
   `release.yml` y entorno `pypi` o `testpypi`.
   No reserva el nombre: queda libre hasta la primera publicación.
   Todos los paquetes comparten repositorio, workflow y entorno, y cada índice sólo admite un *pending publisher* con
   esa combinación. Se registran de uno en uno: el siguiente, cuando el anterior ya se haya usado para publicar.
3. Activar *Private vulnerability reporting* (Settings → Advanced Security), que es el canal de `SECURITY.md`.
4. Activar *Allow GitHub Actions to create and approve pull requests* (Settings → Actions → General). Sin ese
   permiso no se puede abrir el pull request de release.
5. Opcional: exigir el check `changelog` en las reglas de la rama `main`, para no fusionar sin etiqueta.

## Cómo se decide la versión

Cada pull request lleva una etiqueta `change:` y, si el usuario lo va a notar, una sección "Changelog" en su
descripción ([CONTRIBUTING.md](../CONTRIBUTING.md#changelog-and-version)). Al llegar algo a `main`,
`prepare-release.yml` reúne lo fusionado desde la última etiqueta de cada paquete, incluidos los pull
requests apilados, y abre o actualiza un pull request **Release** por paquete, con la versión, `uv.lock` y el
changelog. Sólo cuenta lo que la sección "Changelog" asigna a ese paquete.

| Versión actual | Cambios | Siguiente |
| --- | --- | --- |
| Todavía sin publicar ninguna | cualquiera | la que ya está en `pyproject.toml` |
| `0.1.0a1` | cualquiera | `0.1.0a2` |
| `0.1.0` | sólo `change: fix` o `change: internal` | `0.1.1` |
| `0.1.0` | algún `change: feature` o `change: breaking` | `0.2.0` |

Para cambiar de etapa se añade una etiqueta al pull request de release: `release: alpha`, `release: beta`,
`release: rc` o `release: stable`. Por ejemplo, `release: beta` lleva de `0.1.0a3` a `0.1.0b1`, y `release: alpha`
lleva de `0.1.0` a `0.2.0a1`. Las reglas a partir de 1.0 no están decididas, y el script se detiene ahí.

Los que dependen del núcleo declaran un rango, como `odeem>=0.1.0a1,<0.2`. Si la siguiente versión del núcleo queda
fuera, la preparación falla al resolver `uv.lock`: primero hay que ampliar el rango en un pull request.

Si un paquete no tiene entradas, no hay release. Un pull request fusionado sin etiqueta detiene la preparación con
un error que dice cuál es. Se corrige en ese pull request y se vuelve a ejecutar *Prepare release* a mano, igual que
para retocar un texto del changelog. Un commit subido a `main` sin pull request no aparece en el changelog.

## Cada versión

1. Revisar el pull request **Release `paquete` X**. Si el paquete necesita algo nuevo del núcleo, publicar antes el
   núcleo y subir su versión mínima. GitHub no inicia solo su CI porque lo abre un workflow: hay que pulsar
   *Approve workflows to run*.
2. Fusionarlo. Eso crea la etiqueta `paquete-vX` en ese commit e inicia `release.yml`, que repite la CI, construye
   una sola vez, prueba el wheel, también con cada extra, con las dependencias que hay en PyPI y publica en TestPyPI.
   Si la etiqueta se creó pero `release.yml` no arrancó, se inicia a mano eligiendo esa etiqueta.
3. Probarlo allí, con el nombre y la versión del paquete:

   ```bash
   uv run --isolated --no-project --with odeem==0.1.0a1 --prerelease allow \
     --index https://test.pypi.org/simple/ --index-strategy unsafe-best-match \
     packages/odeem/tests/smoke.py 0.1.0a1
   ```

4. Aprobar el entorno `pypi`. Se publican esos mismos archivos.
   Después, el workflow crea el release de GitHub con el texto del changelog.
5. Repetir la prueba contra PyPI.

Si una versión sale mal, se publica otra y, si hace falta, se retira la anterior (*yank*) en PyPI.
