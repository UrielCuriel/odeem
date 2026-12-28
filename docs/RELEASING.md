# Publicar una versión de Odeem

Publicar es definitivo: PyPI no permite reemplazar una versión. Nada se publica sin una etiqueta y la aprobación
del mantenedor.

## Una sola vez

1. En GitHub, crear los entornos `testpypi` y `pypi` (Settings → Environments). En `pypi`, activar *Required
   reviewers* con el mantenedor. **Sin ese paso no hay aprobación manual:** GitHub crea el entorno sin
   protección la primera vez que se usa.
2. En [PyPI](https://pypi.org/manage/account/publishing/) y en
   [TestPyPI](https://test.pypi.org/manage/account/publishing/), registrar un *pending publisher*: proyecto
   `odeem`, propietario `UrielCuriel`, repositorio `odeem`, workflow `release.yml` y entorno `pypi` o `testpypi`.
   No reserva el nombre: queda libre hasta la primera publicación.
3. Activar *Private vulnerability reporting* (Settings → Advanced Security), que es el canal de `SECURITY.md`.

## Cada versión

1. En un pull request, cambiar la versión con `uv version --package odeem <versión>` y poner la fecha en
   `packages/odeem/CHANGELOG.md` (`## 0.1.0a1 — 2026-12-31`).
2. Con el pull request fusionado y la CI en verde, etiquetar ese commit de `main`:

   ```bash
   git tag odeem-v0.1.0a1 && git push origin odeem-v0.1.0a1
   ```

3. El workflow comprueba la etiqueta, repite la CI, construye una sola vez y publica en TestPyPI. Probarlo allí:

   ```bash
   uv run --isolated --no-project --with odeem==0.1.0a1 --prerelease allow \
     --index https://test.pypi.org/simple/ --index-strategy unsafe-best-match \
     packages/odeem/tests/smoke.py 0.1.0a1
   ```

4. Aprobar el entorno `pypi`. Se publican esos mismos archivos.
5. Repetir la prueba contra PyPI y crear el release de GitHub con el texto del changelog.

Si una versión sale mal, se publica otra y, si hace falta, se retira la anterior (*yank*) en PyPI.
