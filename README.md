# manga-dl — Manual de uso

`manga-dl` es una herramienta de línea de comandos en Python que descarga mangas desde varias fuentes (APIs o sitios scrapeados) y los guarda en archivos CBZ, uno por volumen. Cada CBZ lleva un `ComicInfo.xml` con la serie, el volumen y marcadores de fin de capítulo, que leen lectores como Komga, Kavita, YACReader o Mihon.

El flujo siempre es el mismo:

1. **buscar** el manga en una fuente para obtener su ID (si la fuente lo permite).
2. **info** para ver cómo se reparten los capítulos en volúmenes.
3. **descargar** los volúmenes o capítulos que quieras.

## Instalación

Requiere Python 3.10 o superior. Desde la carpeta del proyecto:

```bash
pipx install --editable .   # instala el comando manga-dl con sus dependencias
manga-dl                    # modo interactivo
manga-dl --help             # comandos sin menús
```

Con `--editable`, los cambios en `manga_dl.py` se aplican al momento sin reinstalar. Para quitarlo: `pipx uninstall manga-dl`.

Sin instalar también funciona: `pip install -r requirements.txt` y luego `python manga_dl.py ...` con los mismos argumentos.

## Fuentes

| Fuente | Sitio | Buscar por nombre | ID que acepta | Volúmenes | Estado |
| --- | --- | --- | --- | --- | --- |
| `mangadex` | [MangaDex API](https://api.mangadex.org/docs/) (oficial) | Sí | UUID o URL `mangadex.org/title/...` | Sí, de la propia API | Probada |
| `inmanga` | [inmanga.com](https://inmanga.com/) | Sí | UUID o URL `inmanga.com/ver/manga/...` | No: usar `--fin-volumenes` | Probada |
| `novelcool` | [es.novelcool.com](https://es.novelcool.com/) | Sí | ID de la obra, URL de la ficha (`/novel/...`) o URL de un capítulo (`/c/...`) | No: usar `--fin-volumenes` | Funciona |
| `lxd` | `s2.cdnlxd.xyz` (la de `crear_cbz.py`) | No | ID numérico, ej. `1390` | No: usar `--fin-volumenes` | Probada |
| `zonatmo` | zonatmo.net (API WordPress `/wp-json/seventi-manga/v1`) | No | ID de post o URL del manga | Solo si la API los trae | Experimental, sin probar |

Notas por fuente:

- **MangaDex**: por defecto pide traducciones `es-la` y, si no hay, `es`. Se cambia con `--idioma` (ej. `--idioma en`). La agrupación en volúmenes y la numeración dependen del grupo que tradujo, así que conviene revisar con `info` antes de descargar.
- **InManga**: catálogo grande en español. Algunos capítulos antiguos vienen fusionados.
- **NovelCool**: necesita `beautifulsoup4` (incluido en las dependencias). Los enlaces de la ficha pasan por páginas de redirección; la fuente las resuelve hasta el lector y saca de ahí la lista completa de capítulos. Si falla, pasa directamente la URL de un capítulo abierto en el navegador.
- **lxd**: no hay índice.
- **TMO** (zonatmo.net / zonatmo.org): la fuente está escrita a partir del esquema público de su API, pero no se ha probado; puede requerir ajustes. Las APIs no oficiales de GitHub ([TuMangaOnline-api](https://github.com/julioolivares90/TuMangaOnline-api), [TMOAPI](https://github.com/christ-gm/TMOAPI--Unofficial)) apuntan a dominios antiguos.

## Comandos (sin menús)

Para scripts o si se prefiere escribir el comando directamente. Forma general: `manga-dl <comando> <fuente> <manga> [opciones]`

En `info` y `descargar`, `<manga>` puede ser el ID, la URL o **el nombre**. Con un nombre (`mangadex`, `inmanga` y `novelcool`), se busca y te deja elegir de una lista numerada; si hay un único resultado, lo usa directamente:

```bash
manga-dl descargar inmanga "berserk" --fin-volumenes 3,7 --volumenes 1-2
```

**buscar** devuelve el ID y el título de cada coincidencia (`mangadex`, `inmanga` y `novelcool`):

```bash
manga-dl buscar inmanga "berserk"
manga-dl buscar mangadex "dr stone"
manga-dl buscar novelcool "umineko"
```

**info** lista los volúmenes con su rango de capítulos, sin descargar nada. Acepta `--fin-volumenes` para ver cómo quedaría una agrupación manual:

```bash
manga-dl info mangadex cfc3d743-bd89-48e2-991f-63e680cc4edf
manga-dl info inmanga 5cc13fca-2e10-41e7-bbca-d70353d6a55a --fin-volumenes 3,7,11
```

**descargar** crea un CBZ por volumen:

```bash
# Volúmenes 1 a 3 de MangaDex, con página separadora entre capítulos
manga-dl descargar mangadex cfc3d743-bd89-48e2-991f-63e680cc4edf --volumenes 1-3 --separador

# InManga, agrupando a mano: vol. 1 = caps 1-3, vol. 2 = caps 4-7
manga-dl descargar inmanga 5cc13fca-2e10-41e7-bbca-d70353d6a55a --fin-volumenes 3,7 --volumenes 1-2

# NovelCool, agrupando cada volumen a mano
manga-dl descargar novelcool "https://es.novelcool.com/novel/<obra>.html" --fin-volumenes 8,16,24

# Fuente lxd, quitando la página de créditos del fansub
manga-dl descargar lxd 1390 --fin-volumenes 8,16,24,31 --quitar-ultima

# Un rango de capítulos en un solo archivo
manga-dl descargar inmanga 5cc13fca-2e10-41e7-bbca-d70353d6a55a --capitulos 10-20 --un-archivo
```

## Opciones

| Opción | Comandos | Qué hace |
| --- | --- | --- |
| `--volumenes 1-3` | descargar | Solo esos volúmenes. Acepta `2`, `1-3` o `4-` (del 4 en adelante) |
| `--capitulos 10-20` | info, descargar | Solo esos capítulos; mismo formato que `--volumenes` |
| `--fin-volumenes 8,16,24` | info, descargar | Último capítulo de cada volumen. Sustituye los volúmenes de la fuente; lo que pase del último va a "Sin volumen" |
| `--idioma es-la es` | info, descargar | Idiomas de MangaDex en orden de prioridad (por defecto `es-la es`) |
| `--un-archivo` | descargar | Todo en un solo CBZ en vez de uno por volumen |
| `--separador` | descargar | Inserta una página "Fin del Capítulo N" tras cada capítulo |
| `--quitar-ultima` | descargar | Quita la última página de cada capítulo (créditos del fansub) |
| `--ahorro` | descargar | MangaDex: imágenes comprimidas (`data-saver`), mucho más ligeras |
| `--salida DIR` | descargar | Carpeta de salida (por defecto `descargas`) |
| `--titulo NOMBRE` | descargar | Nombre a usar en carpeta y archivos |
| `--sobrescribir` | descargar | Rehace CBZ que ya existen (por defecto se saltan, así puedes reanudar) |
| `--hilos 8` | descargar | Páginas descargadas en paralelo (por defecto 8). Bájalo si una fuente empieza a dar errores |

## Formato de salida

Los archivos quedan en `descargas/<Título>/`:

```
descargas/Berserk/
  Berserk-1.cbz
  Berserk-2.cbz
  Berserk-sin-volumen.cbz
```

- **Imágenes**: se guardan con su formato real (jpg, png, webp) y nombres como `c00001_00_p0001.jpg`, que ordenan bien capítulos decimales como 10.5.
- **ComicInfo.xml**: incluye `Series`, `Volume`, `PageCount`, `LanguageISO` y un marcador por capítulo ("Fin del Capítulo 8 — Fin del Volumen 1" en el último).
- **Descargas interrumpidas**: primero se escribe un `.cbz.part` y se renombra al terminar, así un volumen a medias nunca se confunde con uno completo.

## Limitaciones

- **ZonaTMO no está verificada**: el formato de sus respuestas se dedujo del esquema publicado; puede requerir ajustes la primera vez.
- **Sin búsqueda en lxd ni zonatmo**: hay que conocer el ID o la URL.
- **Volúmenes de MangaDex**: si el grupo traductor no los rellenó, los capítulos caen en "Sin volumen"; usa `--fin-volumenes`.
- **Límites de MangaDex**: su servidor solo permite pedir unas 40 listas de páginas por minuto, así que el script deja al menos 1,5 s entre capítulos. Las imágenes en sí se bajan en paralelo.
- **NovelCool depende de su HTML y de sus redirecciones**: si el sitio cambia la ficha, el lector o los enlaces intermedios, la fuente dejará de encontrar capítulos.
- **Los sitios cambian**: InManga, NovelCool, lxd y ZonaTMO no son APIs oficiales y pueden dejar de funcionar sin aviso.
