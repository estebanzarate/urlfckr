# urlfckr

Crawler recursivo para descubrir URLs y subdominios de un dominio.

## Características

- Extrae URLs de HTML (todas las etiquetas y atributos), JavaScript, CSS, comentarios, cabeceras HTTP, `robots.txt` y `sitemap.xml`.
- Resuelve rutas relativas y respeta la etiqueta `<base>`.
- Detecta subdominios anidados y resuelve sus direcciones IP.
- No hace peticiones fuera del alcance definido.
- Permite detener un escaneo y reanudarlo.
- Exporta resultados en TXT y JSON.
- Genera un reporte de URLs organizado.
- Genera un reporte HTML con árbol plegable, búsqueda y filtros.
- Lista archivos que pueden contener información sensible.
- Detecta secretos expuestos: claves, tokens y contraseñas.

## Requisitos

- Python 3.10 o superior
- httpx, beautifulsoup4 y tldextract 5.3 o superior

## Instalación

Con pipx:

```bash
pipx install git+https://github.com/estebanzarate/urlfckr
```

Para actualizar:

```bash
pipx install --force git+https://github.com/estebanzarate/urlfckr
```

Para desarrollo:

```bash
git clone https://github.com/estebanzarate/urlfckr
cd urlfckr
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
pytest
```

## Uso

Escaneo básico:

```bash
urlfckr -u https://example.com
```

Recorrer el alcance completo de un programa en un solo escaneo:

```bash
urlfckr -l scope.txt --html report
```

El archivo lleva una entrada por línea:

```
https://app.example.com/login
api.example.com
*.example.org
!blog.example.org
```

| Entrada | Alcance |
|---|---|
| URL o host | Solo ese host, completo |
| `*.dominio` | Sus subdominios, sin incluir el dominio raíz |
| `!entrada` | Excluida, con prioridad sobre las demás |

Con `-l` las cabeceras personalizadas solo se envían si se indica `--headers-all-hosts` o un host con `-u`. Los subdominios encontrados fuera del alcance se informan, pero no se solicitan. El límite de `-m` es para todo el escaneo.

Guardar los resultados:

```bash
urlfckr -u https://example.com -o audit --lists -j
```

Reporte de URLs:

```bash
urlfckr -u https://example.com --urls urls.txt
```

Reporte HTML y lista de documentos verificados:

```bash
urlfckr -u https://example.com --html report.html --docs docs.txt --verify
```

Guardar los secretos detectados:

```bash
urlfckr -u https://example.com --secrets secrets.txt
```

Buscar solo ciertas extensiones:

```bash
urlfckr -u https://example.com --docs docs.txt --ext pdf,docx,xlsx
```

Escaneo autenticado a través de un proxy:

```bash
urlfckr -u https://example.com -H "Cookie: session=abc" -p http://127.0.0.1:8080 -k
```

Detener con `Ctrl+C` y reanudar:

```bash
urlfckr -u https://example.com --session audit.session
urlfckr --session audit.session
```

## Opciones principales

| Opción | Descripción | Predeterminado |
|---|---|---|
| `-u`, `--url` | URL objetivo | |
| `-l`, `--list` | Archivo con el alcance del programa | |
| `-s`, `--scope` | Dominio raíz del alcance | Dominio registrable |
| `-d`, `--max-depth` | Profundidad máxima (0 = sin límite) | 0 |
| `-m`, `--max-pages` | Máximo de URLs solicitadas (0 = sin límite) | 5000 |
| `--max-variants` | Máximo de URLs similares (0 = sin límite) | 30 |
| `-w`, `--workers` | Peticiones simultáneas | 5 |
| `-r`, `--rate-limit` | Segundos entre peticiones | 0.2 |
| `-x`, `--exclude` | Expresión regular de URLs a omitir | |
| `-o`, `--output` | Prefijo de todos los archivos generados | |
| `--lists` | Listas planas de subdominios y URLs | No se guarda |
| `-j`, `--json` | Exportar también en JSON | |
| `--urls` | Archivo para el reporte de URLs | No se guarda |
| `--html` | Archivo para el reporte HTML | No se guarda |
| `--docs` | Archivo para la lista de documentos | No se guarda |
| `--ext` | Extensiones para `--docs` y `--html` | Documentos, comprimidos, respaldos, configuración y claves |
| `--verify` | Comprobar los documentos con peticiones HEAD | |
| `--secrets` | Archivo para los secretos detectados | No se guarda |
| `--show-secrets` | Guardar los secretos sin enmascarar | Enmascarados |
| `--session` | Archivo para guardar y reanudar el avance | |
| `-v`, `--verbose` | Mostrar una línea por URL solicitada | |

La lista completa se muestra con `urlfckr -h`.

## Archivos de salida

Cada flag acepta un nombre opcional. Sin nombre usa `urls.txt`, `html.html`, `docs.txt`, `secrets.txt`, `session.session` o `results.json`, y la extensión se agrega si falta. Con `-o audit`, todos los nombres llevan el prefijo `audit_`. Los archivos existentes se sobrescriben, salvo la sesión, que se reanuda. Si no hay contenido, el archivo no se crea y se indica el motivo.

| Flag | Contenido |
|---|---|
| `-o` | Nada por sí solo; define el prefijo |
| `--lists` | Listas planas de subdominios, URLs y URLs externas |
| `-j` | Todos los resultados, para procesar con otras herramientas |
| `--urls` | URLs en texto, organizadas por interés, parámetros y host |
| `--html` | Vista interactiva de los resultados |
| `--docs` | Solo archivos que pueden ser sensibles |
| `--secrets` | Solo secretos detectados |
| `--session` | Estado para reanudar el escaneo |

Con `-o audit --lists -j` se generan las listas y el JSON:

| Archivo | Contenido |
|---|---|
| `audit_subdomains.txt` | Subdominios encontrados |
| `audit_paths.txt` | URLs dentro del alcance |
| `audit_external.txt` | URLs fuera del alcance |
| `audit_results.json` | Detalle completo (con `-j`) |

El reporte de `--urls` tiene cuatro secciones: rutas interesantes (según el nombre o el código de respuesta), parámetros, URLs visitadas por host y URLs no solicitadas.

## Comportamiento

- Las cabeceras personalizadas se envían solo al host objetivo. Use `--headers-all-hosts` para enviarlas a todos los subdominios.
- Se omiten las URLs que parecen cerrar sesión o eliminar datos. Use `--no-default-exclude` para incluirlas.
- El archivo de sesión no guarda las cabeceras; deben indicarse de nuevo al reanudar.
- Los secretos se detectan por patrones y deben verificarse. Se incluyen también en el HTML, el JSON y la sesión.
- No se ejecuta JavaScript.
