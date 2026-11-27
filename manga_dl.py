#!/usr/bin/env python3
"""
manga_dl.py — Descarga mangas desde varias fuentes y los empaqueta en CBZ por volumen.

Fuentes:
  mangadex  API oficial (api.mangadex.org). Búsqueda por nombre + volúmenes reales.
  inmanga   inmanga.com (español). Búsqueda por nombre; sin volúmenes (usa --fin-volumenes).
  novelcool es.novelcool.com (HTML). Búsqueda por nombre; ID de la obra o URL /novel/...html.
            Sin volúmenes (usa --fin-volumenes).
  lxd       CDN s2.cdnlxd.xyz (el del script original). Solo por ID numérico;
            los volúmenes se definen a mano con --fin-volumenes.
  zonatmo   EXPERIMENTAL. API REST pública de WordPress de zonatmo.net
            (/wp-json/seventi-manga/v1). Por ID de post o URL del manga.

Instalación como comando:  pipx install .   (luego: manga-dl para el modo interactivo,
                                                     o manga-dl --help para los comandos)

Ejemplos:
  manga-dl buscar mangadex "berserk"
  manga-dl info mangadex 801513ba-a712-498c-8f57-cae55b38cc92
  manga-dl descargar mangadex "berserk" --volumenes 1-3
  manga-dl descargar mangadex "https://mangadex.org/title/801513ba-..." --capitulos 1-10 --un-archivo
  manga-dl descargar lxd 1390 --fin-volumenes 8,16,24,31 --quitar-ultima
"""
from __future__ import annotations

__version__ = "1.0.0"

import argparse
import io
import json
import re
import sys
import time
import threading
import zipfile
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urljoin, urlparse, parse_qs

import requests
from PIL import Image, ImageDraw

SIN_VOLUMEN = "sin-volumen"


# Modelos

@dataclass
class Capitulo:
    numero: float
    volumen: str
    ref: object
    titulo: str = ""

    @property
    def etiqueta(self) -> str:
        n = int(self.numero) if self.numero == int(self.numero) else self.numero
        return f"Capítulo {n}"


@dataclass
class Manga:
    id: str
    titulo: str
    capitulos: list[Capitulo] = field(default_factory=list)


# Fuentes

class Fuente:
    nombre = ""
    descripcion = ""
    headers: dict[str, str] = {}

    def __init__(self, hilos: int = 8) -> None:
        self.s = requests.Session()
        adaptador = requests.adapters.HTTPAdapter(pool_connections=4, pool_maxsize=max(hilos * 2, 10))
        self.s.mount("https://", adaptador)
        self.s.mount("http://", adaptador)
        self.s.headers.update(self.headers)

    def buscar(self, consulta: str) -> list[tuple[str, str]]:
        raise SystemExit(f"La fuente '{self.nombre}' no permite búsqueda por nombre: usa un ID o URL.")

    def manga(self, ident: str, opts: argparse.Namespace) -> Manga:
        raise NotImplementedError

    def paginas(self, cap: Capitulo) -> list[str]:
        """URLs de las imágenes del capítulo, en orden."""
        raise NotImplementedError

    def descargar_imagen(self, url: str) -> bytes | None:
        for intento in range(3):
            try:
                r = self.s.get(url, timeout=30)
            except requests.RequestException:
                time.sleep(2 * (intento + 1))
                continue
            if r.status_code == 200 and r.headers.get("Content-Type", "").startswith("image/"):
                return r.content
            if r.status_code in (404, 403):
                return None
            time.sleep(2 * (intento + 1))
        return None

class NovelCool(Fuente):
    nombre = "novelcool"
    descripcion = "NovelCool (es). Búsqueda por nombre; ID de la obra o URL."
    URLS = {
        "en": "https://www.novelcool.com",
        "es": "https://es.novelcool.com",
        "br": "https://br.novelcool.com",
        "it": "https://it.novelcool.com",
        "ru": "https://ru.novelcool.com",
        "de": "https://de.novelcool.com",
    }
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (X11; Linux x86_64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "es-419,es;q=0.9",
        "Upgrade-Insecure-Requests": "1",
    }

    def __init__(self, hilos: int = 8) -> None:
        super().__init__(hilos)
        self._base_url = self.URLS["es"]
        self._sesion_iniciada = False
        global BeautifulSoup
        try:
            from bs4 import BeautifulSoup
        except ImportError:
            raise SystemExit("NovelCool necesita beautifulsoup4: pipx inject manga-dl beautifulsoup4")

    def _resolver_rds(self, url_rds: str, origen: str) -> str | None:
        r = self.s.get(
            url_rds,
            headers={
                "Referer": f"{origen.rstrip('/')}/",
                "Sec-Fetch-Dest": "document",
                "Sec-Fetch-Mode": "navigate",
                "Sec-Fetch-Site": "cross-site",
                "Sec-Fetch-User": "?1",
            },
            timeout=30,
        )
        if not r.ok:
            return None

        m = re.search(
            r"""(?:document|window)?\.?location(?:\.href)?\s*=\s*['"](https?://[^'"]+)['"]""",
            r.text,
        )
        if not m:
            return None

        destino = m.group(1)
        p = urlparse(destino)
        qs = parse_qs(p.query)
        tipo = qs.get("type", [None])[0]
        cid = qs.get("cid", [None])[0]
        if tipo and cid:
            return f"{p.scheme}://{p.netloc}/c/{tipo}/{cid}/"
        return destino

    def _asegurar_cookies(self) -> None:
        if self._sesion_iniciada:
            return
        try:
            self.s.get(f"{self._base_url}/", timeout=20)
        except requests.RequestException:
            pass
        self._sesion_iniciada = True

    def _html(self, url: str, referer: str | None = None) -> tuple[str, "BeautifulSoup"]:
        self._asegurar_cookies()
        r = self.s.get(url, headers={"Referer": referer or f"{self._base_url}/"}, timeout=30)
        if not r.ok:
            raise SystemExit(f"NovelCool respondió {r.status_code} en {url}")
        return r.url, BeautifulSoup(r.text, "html.parser")

    @staticmethod
    def _texto(nodo) -> str:
        return nodo.get_text(" ", strip=True) if nodo else ""

    @staticmethod
    def _num_capitulo(texto: str, fallback: float) -> float:
        m = re.search(r"(\d+(?:\.\d+)?)", texto)
        return float(m.group(1)) if m else fallback

    @staticmethod
    def _id_obra(href: str) -> str:
        return href.rstrip("/").split("/")[-1].removesuffix(".html")

    def _url_obra(self, ident: str) -> str:
        if ident.startswith("http"):
            p = urlparse(ident)
            self._base_url = f"{p.scheme}://{p.netloc}"
            return ident
        return f"{self._base_url}/novel/{ident.removesuffix('.html')}.html"

    def buscar(self, consulta: str) -> list[tuple[str, str]]:
        _, soup = self._html(f"{self._base_url}/search/?wd={requests.utils.quote(consulta)}")
        resultados: list[tuple[str, str]] = []
        for libro in soup.select(".book-list .book-item"):
            enlace = (
                libro.select_one(".book-info a[href*='/novel/']")
                or libro.select_one(".book-pic a[href*='/novel/']")
                or libro.select_one("a[href*='/novel/']")
            )
            nombre = self._texto(libro.select_one(".book-info .book-name")) or self._texto(libro.select_one(".book-name"))
            if not enlace or not nombre:
                continue
            tipo = self._texto(libro.select_one(".book-type"))
            fecha = self._texto(libro.select_one(".book-info .book-data-time"))
            extra = " · ".join(x for x in (tipo, fecha) if x)
            url_obra = urljoin(f"{self._base_url}/", enlace["href"])
            resultados.append((url_obra, f"{nombre}  [{extra}]" if extra else nombre))
        return resultados

    def _extraer_desde_lector(self, url_lector: str, soup: "BeautifulSoup", fallback_id: str, fallback_titulo: str) -> Manga | None:
        select = soup.find("select", {"onchange": "location.href=this.value;"})
        if not select:
            return None

        p = urlparse(url_lector)
        base_lector = f"{p.scheme}://{p.netloc}"
        self._base_url = base_lector

        h2 = soup.select_one(".mangaread-top .title h2")
        titulo = self._texto(h2) or fallback_titulo
        m_id = re.search(r'book_id\s*=\s*"(\d+)"', str(soup))
        mid = m_id.group(1) if m_id else fallback_id

        manga = Manga(mid, titulo)
        opciones = select.find_all("option")
        for idx, opt in enumerate(reversed(opciones), start=1):
            val = opt.get("value")
            if not val:
                continue
            url_cap = urljoin(f"{base_lector}/", val)
            nombre_cap = self._texto(opt)
            num = self._num_capitulo(nombre_cap, float(idx))
            manga.capitulos.append(Capitulo(num, SIN_VOLUMEN, url_cap, nombre_cap))

        return manga

    def manga(self, ident: str, opts: argparse.Namespace) -> Manga:
        if ident.startswith("http") and "/novel/" not in ident:
            url_final, soup = self._html(ident)
            m = self._extraer_desde_lector(url_final, soup, ident, ident)
            if m and m.capitulos:
                m.capitulos.sort(key=lambda c: c.numero)
                return m

        url = self._url_obra(ident)
        origen = self._base_url
        _, soup = self._html(url)

        info = soup.select_one(".bk-intro") or soup.select_one(".bookinfo-module")
        if not info:
            raise SystemExit(f"No se pudo leer la ficha de NovelCool en {url}")
        titulo = self._texto(info.select_one(".bookinfo-title")) or self._id_obra(url)
        mid = self._id_obra(url)

        items = soup.select(".chapter-item-list .chp-item")
        if not items:
            raise SystemExit(f"'{titulo}' no tiene capítulos en NovelCool.")

        primer_a = items[-1].select_one("a[href]")
        if primer_a:
            url_rds = urljoin(f"{origen}/", primer_a["href"])
            url_lector = self._resolver_rds(url_rds, origen)
            if url_lector:
                url_final, soup_lector = self._html(url_lector, referer=f"{origen}/")
                m_lector = self._extraer_desde_lector(url_final, soup_lector, mid, titulo)
                if m_lector and m_lector.capitulos:
                    m_lector.capitulos.sort(key=lambda c: c.numero)
                    return m_lector

        raise SystemExit(
            f"No se pudo resolver el lector para '{titulo}'. "
            "Abre un capítulo en tu navegador y pasa la URL /c/<tipo>/<cid>/."
        )

    def paginas(self, cap: Capitulo) -> list[str]:
        r = self.s.get(cap.ref, headers={"Referer": f"{self._base_url}/"}, timeout=30)
        if not r.ok:
            raise SystemExit(f"NovelCool respondió {r.status_code} en {cap.ref}")

        match = re.search(r"all_imgs_url:\s*\[(.*?)\]", r.text, re.DOTALL)
        if match:
            urls = re.findall(r'"(https?://[^"]+\.(?:webp|jpg|jpeg|png)[^"]*)"', match.group(1))
            if urls:
                return list(dict.fromkeys(urls))

        print(f"    ! no se encontró 'all_imgs_url' en {cap.ref}")
        return []

    def descargar_imagen(self, url: str) -> bytes | None:
        headers = {"Referer": f"{self._base_url}/"}
        for intento in range(3):
            try:
                r = self.s.get(url, headers=headers, timeout=30)
            except requests.RequestException:
                time.sleep(2 * (intento + 1))
                continue
            if r.status_code == 200 and r.headers.get("Content-Type", "").startswith("image/"):
                return r.content
            if r.status_code in (403, 404, 502, 503):
                fallback = re.sub(r"es\d+\.", "es3.", url, flags=re.IGNORECASE)
                if fallback != url:
                    r_bak = self.s.get(fallback, headers=headers, timeout=30)
                    if r_bak.status_code == 200 and r_bak.headers.get("Content-Type", "").startswith("image/"):
                        return r_bak.content
                if r.status_code in (403, 404):
                    return None
            time.sleep(2 * (intento + 1))
        return None


class MangaDex(Fuente):
    nombre = "mangadex"
    descripcion = "API oficial de MangaDex. Búsqueda por nombre y volúmenes reales."
    API = "https://api.mangadex.org"
    headers = {"User-Agent": "manga-dl-script/1.0"}

    def _get(self, path: str, **params) -> dict:
        for _ in range(5):
            r = self.s.get(f"{self.API}{path}", params=params, timeout=30)
            if r.status_code == 429:
                espera = int(r.headers.get("X-RateLimit-Retry-After", 0)) - time.time()
                time.sleep(min(max(espera, 5), 120))
                continue
            r.raise_for_status()
            return r.json()
        raise RuntimeError(f"MangaDex: demasiados 429 en {path}")

    @staticmethod
    def _id(ident: str) -> str:
        m = re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", ident)
        if not m:
            raise SystemExit("MangaDex necesita el UUID del manga (o su URL). Usa 'buscar' primero.")
        return m.group(0)

    @staticmethod
    def _titulo(attrs: dict) -> str:
        t = attrs.get("title", {})
        return t.get("es-la") or t.get("es") or t.get("en") or next(iter(t.values()), "?")

    def buscar(self, consulta: str) -> list[tuple[str, str]]:
        d = self._get("/manga", title=consulta, limit=15, **{"order[relevance]": "desc"})
        out = []
        for m in d["data"]:
            langs = ",".join(l for l in m["attributes"].get("availableTranslatedLanguages") or [] if l and l.startswith("es"))
            out.append((m["id"], f"{self._titulo(m['attributes'])}  [es: {langs or '—'}]"))
        return out

    def manga(self, ident: str, opts: argparse.Namespace) -> Manga:
        mid = self._id(ident)
        info = self._get(f"/manga/{mid}")["data"]
        manga = Manga(mid, self._titulo(info["attributes"]))
        params = {"translatedLanguage[]": opts.idioma}
        agg = self._get(f"/manga/{mid}/aggregate", **params)["volumes"]
        if not agg:
            raise SystemExit(f"Sin capítulos en idioma(s) {opts.idioma}. Prueba otro --idioma (ej. es, en).")
        for vol, vdata in agg.items():
            chs = vdata["chapters"].values() if isinstance(vdata["chapters"], dict) else vdata["chapters"]
            for ch in chs:
                try:
                    num = float(ch["chapter"])
                except (TypeError, ValueError):
                    num = 0.0
                volumen = SIN_VOLUMEN if vol in ("none", "", None) else vol
                manga.capitulos.append(Capitulo(num, volumen, ch["id"]))
        manga.capitulos.sort(key=lambda c: c.numero)
        return manga

    def paginas(self, cap: Capitulo) -> list[str]:
        with self._lock:
            espera = self._ultimo_at_home + 1.5 - time.monotonic()
            if espera > 0:
                time.sleep(espera)
            self._ultimo_at_home = time.monotonic()
        d = self._get(f"/at-home/server/{cap.ref}")
        calidad = "data-saver" if self.ahorro else "data"
        archivos = d["chapter"]["dataSaver" if self.ahorro else "data"]
        return [f"{d['baseUrl']}/{calidad}/{d['chapter']['hash']}/{f}" for f in archivos]

    ahorro = False
    _lock = threading.Lock()
    _ultimo_at_home = 0.0


class Lxd(Fuente):
    """CDN con URLs predecibles: /{manga_id}/{capitulo}/{pagina}.png"""
    nombre = "lxd"
    descripcion = "CDN s2.cdnlxd.xyz. Solo ID numérico; volúmenes con --fin-volumenes."
    BASE = "https://s2.cdnlxd.xyz/{manga_id}/{chapter}/{page}.png"
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}

    def manga(self, ident: str, opts: argparse.Namespace) -> Manga:
        if not ident.isdigit():
            raise SystemExit("lxd necesita el ID numérico del manga (ej. 1390).")
        self._mid = ident
        manga = Manga(ident, f"manga_{ident}")
        ini, fin = opts.rango_cap or (1, None)
        vacios, cap = 0, int(ini)
        print("Sondeando capítulos disponibles…")
        while (fin is None or cap <= fin) and vacios < 3:
            url = self.BASE.format(manga_id=ident, chapter=cap, page=1)
            r = self.s.head(url, timeout=15)
            if r.status_code == 200:
                manga.capitulos.append(Capitulo(float(cap), SIN_VOLUMEN, cap))
                vacios = 0
            else:
                vacios += 1
            cap += 1
        return manga

    def paginas(self, cap: Capitulo) -> list[str]:
        return [self.BASE.format(manga_id=self._mid, chapter=cap.ref, page=p) for p in range(1, 1000)]

    _mid = ""


class ZonaTMO(Fuente):
    """EXPERIMENTAL: no verificado de punta a punta; la forma de las respuestas puede cambiar."""
    nombre = "zonatmo"
    descripcion = "EXPERIMENTAL. zonatmo.net (API WordPress). ID de post o URL."
    SITE = "https://zonatmo.net"
    API = SITE + "/wp-json/seventi-manga/v1"
    headers = {"User-Agent": "manga-dl-script/1.0"}

    def _resolver_id(self, ident: str) -> str:
        if ident.isdigit():
            return ident
        html = self.s.get(ident, timeout=30).text
        for pat in (r"[?&]p=(\d+)", r'"postId"\s*:\s*(\d+)', r'"manga_id"\s*:\s*"?(\d+)', r"postid-(\d+)"):
            m = re.search(pat, html)
            if m:
                return m.group(1)
        raise SystemExit("No pude obtener el ID del manga desde la URL; pásalo numérico.")

    @staticmethod
    def _datos(j):
        return j.get("data", j) if isinstance(j, dict) else j

    def manga(self, ident: str, opts: argparse.Namespace) -> Manga:
        mid = self._resolver_id(ident)
        info = self._datos(self.s.get(f"{self.API}/manga/{mid}", timeout=30).json())
        titulo = (info or {}).get("title") if isinstance(info, dict) else None
        manga = Manga(mid, titulo if isinstance(titulo, str) else f"zonatmo_{mid}")
        chs = self._datos(self.s.get(f"{self.API}/chapters/{mid}", timeout=30).json())
        if isinstance(chs, dict):
            chs = chs.get("items") or chs.get("chapters") or []
        for ch in chs or []:
            try:
                num = float(ch.get("chapter_number") or ch.get("number") or 0)
            except (TypeError, ValueError):
                num = 0.0
            vol = str(ch.get("volume") or ch.get("volume_number") or "") or SIN_VOLUMEN
            manga.capitulos.append(Capitulo(num, vol, ch.get("id") or ch.get("ID"), ch.get("title") or ""))
        if not manga.capitulos:
            raise SystemExit("ZonaTMO no devolvió capítulos (la API pudo cambiar).")
        manga.capitulos.sort(key=lambda c: c.numero)
        return manga

    def paginas(self, cap: Capitulo) -> list[str]:
        d = self._datos(self.s.get(f"{self.API}/chapters/{cap.ref}/images", timeout=30).json())
        if isinstance(d, dict):
            d = d.get("images") or d.get("items") or []
        urls = []
        for img in d or []:
            u = img if isinstance(img, str) else (img.get("url") or img.get("src") or img.get("image_url"))
            if u:
                urls.append(u)
        return urls


class InManga(Fuente):
    """inmanga.com: catálogo en español, endpoints JSON/HTML públicos. No tiene volúmenes."""
    nombre = "inmanga"
    descripcion = "inmanga.com, en español. Búsqueda por nombre; volúmenes con --fin-volumenes."
    SITE = "https://inmanga.com"
    CDN = "https://cdn1.intomanga.com/i/m/{manga}/c/{cap}/o/{pagina}.jpg"
    headers = {"User-Agent": "manga-dl-script/1.0"}
    UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"

    def buscar(self, consulta: str) -> list[tuple[str, str]]:
        r = self.s.post(f"{self.SITE}/manga/getMangasConsultResult", timeout=30, data={
            "filter[queryString]": consulta, "filter[skip]": 0, "filter[take]": 15,
            "filter[sortby]": 1, "filter[broadcastStatus]": 0, "filter[onlyFavorites]": "false", "d": "",
        })
        r.raise_for_status()
        out = []
        for m in re.finditer(rf'href="/ver/manga/[^/"]+/({self.UUID})".*?</em>\s*([^<]+)</h4>', r.text, re.S):
            out.append((m.group(1), m.group(2).strip()))
        return out

    def manga(self, ident: str, opts: argparse.Namespace) -> Manga:
        m = re.search(self.UUID, ident)
        if not m:
            raise SystemExit("inmanga necesita el UUID del manga (o su URL). Usa 'buscar' primero.")
        mid = m.group(0).lower()
        d = self.s.get(f"{self.SITE}/chapter/getall", params={"mangaIdentification": mid}, timeout=30).json()["data"]
        d = json.loads(d) if isinstance(d, str) else d
        res = d.get("result") or []
        if not res:
            raise SystemExit("InManga no devolvió capítulos.")
        self._mid = mid
        primero = min(res, key=lambda c: c["Number"])["Identification"]
        html = self.s.get(f"{self.SITE}/chapter/chapterIndexControls",
                          params={"identification": primero}, timeout=30).text
        t = re.search(r'value="([^"]*)" id="MangaName"', html)
        manga = Manga(mid, t.group(1) if t else f"inmanga_{mid[:8]}")
        for ch in res:
            manga.capitulos.append(Capitulo(float(ch["Number"]), SIN_VOLUMEN, ch["Identification"].lower()))
        manga.capitulos.sort(key=lambda c: c.numero)
        return manga

    def paginas(self, cap: Capitulo) -> list[str]:
        html = self.s.get(f"{self.SITE}/chapter/chapterIndexControls",
                          params={"identification": cap.ref}, timeout=30).text
        sel = re.search(r'<select[^>]*id="PageList"[^>]*>(.*?)</select>', html, re.S)
        if not sel:
            return []
        ops = re.findall(r'<option value="([^"]+)"[^>]*>\s*(\d+)', sel.group(1))
        ops.sort(key=lambda o: int(o[1]))
        return [self.CDN.format(manga=self._mid, cap=cap.ref, pagina=pid) for pid, _ in ops]

    _mid = ""


FUENTES: dict[str, type[Fuente]] = {f.nombre: f for f in (MangaDex, InManga, NovelCool, Lxd, ZonaTMO)}


# CBZ

def imagen_marcador(texto: str, ancho: int = 800, alto: int = 1200) -> bytes:
    img = Image.new("RGB", (ancho, alto), color=(18, 18, 18))
    ImageDraw.Draw(img).text((ancho // 2, alto // 2), texto, fill=(230, 230, 230), anchor="mm")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def comic_info(serie: str, volumen: str, marcadores: dict[int, str], paginas: int) -> bytes:
    root = ET.Element("ComicInfo")
    ET.SubElement(root, "Series").text = serie
    if volumen != SIN_VOLUMEN:
        ET.SubElement(root, "Volume").text = volumen
    ET.SubElement(root, "PageCount").text = str(paginas)
    ET.SubElement(root, "LanguageISO").text = "es"
    pages = ET.SubElement(root, "Pages")
    for idx, texto in sorted(marcadores.items()):
        ET.SubElement(pages, "Page", Image=str(idx), Bookmark=texto)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def extension(datos: bytes) -> str:
    if datos[:3] == b"\xff\xd8\xff":
        return "jpg"
    if datos[:4] == b"RIFF" and datos[8:12] == b"WEBP":
        return "webp"
    if datos[:4] == b"GIF8":
        return "gif"
    return "png"


def descargar_capitulo(fuente: Fuente, cap: Capitulo, pool: ThreadPoolExecutor) -> list[bytes]:
    """Descarga las páginas de un capítulo en paralelo usando el pool compartido."""
    urls = fuente.paginas(cap)
    if not isinstance(fuente, Lxd):
        imagenes = []
        for url, datos in zip(urls, pool.map(fuente.descargar_imagen, urls)):
            if datos is None:
                print(f"    ! falló {url}")
            else:
                imagenes.append(datos)
        return imagenes

    tanda = max(pool._max_workers, 4)
    imagenes = []
    for i in range(0, len(urls), tanda):
        for datos in pool.map(fuente.descargar_imagen, urls[i:i + tanda]):
            if datos is None:
                return imagenes
            imagenes.append(datos)
    return imagenes


def escribir_cbz(fuente: Fuente, manga: Manga, volumen: str, caps: list[Capitulo],
                 destino: Path, opts: argparse.Namespace, al_capitulo=None) -> None:
    """al_capitulo(cap, n_paginas) se llama al terminar cada capítulo (para barras de progreso)."""
    destino.parent.mkdir(parents=True, exist_ok=True)
    tmp = destino.with_suffix(".cbz.part")
    marcadores: dict[int, str] = {}
    idx = 0
    hilos = getattr(opts, "hilos", 8)
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_STORED) as cbz, \
            ThreadPoolExecutor(hilos) as pool, ThreadPoolExecutor(2) as capitulos:
        futuros = [capitulos.submit(descargar_capitulo, fuente, c, pool) for c in caps]
        for cap, fut in zip(caps, futuros):
            imgs = fut.result()
            if opts.quitar_ultima and len(imgs) > 1:
                imgs.pop()
            if not imgs:
                print(f"  {cap.etiqueta}: sin páginas, se omite")
                if al_capitulo:
                    al_capitulo(cap, 0)
                continue
            base = f"c{cap.numero:08.2f}".replace(".", "_")
            for p, datos in enumerate(imgs, 1):
                cbz.writestr(f"{base}_p{p:04d}.{extension(datos)}", datos)
                idx += 1
            etiqueta = f"Fin del {cap.etiqueta}"
            if cap is caps[-1] and volumen != SIN_VOLUMEN:
                etiqueta += f" — Fin del Volumen {volumen}"
            marcadores[idx - 1] = etiqueta
            if opts.separador:
                cbz.writestr(f"{base}_p9999_marcador.png", imagen_marcador(etiqueta))
                idx += 1
            if al_capitulo:
                al_capitulo(cap, len(imgs))
            else:
                print(f"  {cap.etiqueta}: {len(imgs)} páginas")
        cbz.writestr("ComicInfo.xml", comic_info(manga.titulo, volumen, marcadores, idx))
    if idx == 0:
        tmp.unlink()
        print(f"  Volumen {volumen} vacío, no se crea archivo.")
        return
    tmp.rename(destino)
    print(f"→ {destino}")


# CLI

def parse_rango(txt: str | None) -> tuple[float, float | None] | None:
    if not txt:
        return None
    a, _, b = txt.partition("-")
    return (float(a), float(b) if b else (None if txt.endswith("-") else float(a)))


def limpio(nombre: str) -> str:
    return re.sub(r'[\\/:*?"<>|]+', "_", nombre).strip()[:120]


def agrupar(caps: list[Capitulo]) -> dict[str, list[Capitulo]]:
    grupos: dict[str, list[Capitulo]] = {}
    for c in caps:
        grupos.setdefault(c.volumen, []).append(c)

    def clave(v: str):
        try:
            return (0, float(v))
        except ValueError:
            return (1, 0.0)
    return dict(sorted(grupos.items(), key=lambda kv: clave(kv[0])))


def en_rango(valor: float, rango) -> bool:
    if not rango:
        return True
    a, b = rango
    return valor >= a and (b is None or valor <= b)


UUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


def puede_buscar(f: Fuente) -> bool:
    """True si la fuente implementa su propio buscar()."""
    return type(f).buscar is not Fuente.buscar


def resolver_id(f: Fuente, texto: str) -> str:
    """Si 'texto' es un nombre (no un ID ni una URL) y la fuente busca, deja elegir de una lista."""
    if not puede_buscar(f) or UUID_RE.search(texto) or texto.startswith("http"):
        return texto
    res = f.buscar(texto)
    if not res:
        raise SystemExit(f"Sin resultados para '{texto}' en {f.nombre}.")
    if len(res) == 1:
        print(f"Usando: {res[0][1]}")
        return res[0][0]
    for i, (_, titulo) in enumerate(res, 1):
        print(f"  {i:2d}) {titulo}")
    if not sys.stdin.isatty():
        raise SystemExit("Varias coincidencias: pasa el ID exacto (ver 'buscar').")
    while True:
        elec = input(f"Elige [1-{len(res)}] (Enter = 1, q = salir): ").strip().lower()
        if elec in ("q", "salir"):
            raise SystemExit(0)
        if elec == "":
            return res[0][0]
        if elec.isdigit() and 1 <= int(elec) <= len(res):
            return res[int(elec) - 1][0]


def cargar_manga(f: Fuente, opts) -> Manga:
    """Pide el manga a la fuente y, si se indicó --fin-volumenes, reasigna los volúmenes."""
    m = f.manga(resolver_id(f, opts.id), opts)
    if opts.fin_volumenes:
        asignar_volumenes(m, [float(x) for x in opts.fin_volumenes.split(",")])
    return m


def asignar_volumenes(m: Manga, fines: list[float]) -> None:
    """Reparte los capítulos en volúmenes según el último capítulo de cada uno."""
    fines = sorted(fines)
    for c in m.capitulos:
        c.volumen = next((str(i) for i, fin in enumerate(fines, 1) if c.numero <= fin), SIN_VOLUMEN)


def cmd_buscar(f: Fuente, opts) -> None:
    res = f.buscar(opts.consulta)
    if not res:
        print("Sin resultados.")
    for mid, titulo in res:
        print(f"{mid}  {titulo}")


def cmd_info(f: Fuente, opts) -> None:
    m = cargar_manga(f, opts)
    print(f"{m.titulo}  ({len(m.capitulos)} capítulos)")
    for vol, caps in agrupar(m.capitulos).items():
        nums = [c.etiqueta.split()[-1] for c in caps]
        print(f"  Volumen {vol}: {len(caps)} caps ({nums[0]} … {nums[-1]})")


def cmd_descargar(f: Fuente, opts) -> None:
    if isinstance(f, MangaDex):
        f.ahorro = opts.ahorro
    m = cargar_manga(f, opts)
    titulo = limpio(opts.titulo or m.titulo)
    caps = [c for c in m.capitulos if en_rango(c.numero, opts.rango_cap)]
    if opts.rango_vol:
        caps = [c for c in caps if c.volumen != SIN_VOLUMEN and en_rango(float(c.volumen), opts.rango_vol)]
    if not caps:
        raise SystemExit("Ningún capítulo coincide con el filtro.")
    print(f"{m.titulo}: {len(caps)} capítulos → {Path(opts.salida) / titulo}/")
    descargar_capitulos(f, m, caps, titulo, opts)


def nombre_volumen(titulo: str, vol: str) -> str:
    if vol == SIN_VOLUMEN:
        return f"{titulo}-sin-volumen"
    num = float(vol)
    return f"{titulo}-{int(num) if num == int(num) else num}"


def descargar_capitulos(f: Fuente, m: Manga, caps: list[Capitulo], titulo: str, opts,
                        al_volumen=None, al_capitulo=None) -> None:
    """Escribe los CBZ (uno por volumen o uno solo). al_volumen(nombre, caps) avisa al empezar cada archivo."""
    salida = Path(opts.salida) / titulo
    trabajos = ([(SIN_VOLUMEN, titulo, caps)] if opts.un_archivo else
                [(v, nombre_volumen(titulo, v), vc) for v, vc in agrupar(caps).items()])
    for vol, nombre, vcaps in trabajos:
        destino = salida / f"{nombre}.cbz"
        if destino.exists() and not opts.sobrescribir:
            print(f"Ya existe {destino.name}, se omite (usa --sobrescribir).")
            if al_capitulo:
                for c in vcaps:
                    al_capitulo(c, 0)
            continue
        if al_volumen:
            al_volumen(nombre, vcaps)
        else:
            print(f"\n== {nombre} ==")
        escribir_cbz(f, m, vol, vcaps, destino, opts, al_capitulo)


def main() -> None:
    p = argparse.ArgumentParser(
        prog="manga-dl",
        description="Descarga mangas por volumen en CBZ desde varias fuentes.",
        epilog="Ejemplo: manga-dl descargar inmanga \"berserk\" --fin-volumenes 3,7 --volumenes 1-2",
    )
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("fuentes", help="listar las fuentes disponibles")

    b = sub.add_parser("buscar", help="buscar un manga por nombre")
    b.add_argument("fuente", choices=FUENTES)
    b.add_argument("consulta")

    for nombre, ayuda in (("info", "listar volúmenes y capítulos"), ("descargar", "descargar a CBZ")):
        s = sub.add_parser(nombre, help=ayuda)
        s.add_argument("fuente", choices=FUENTES)
        s.add_argument("id", metavar="manga", help="ID, URL o nombre del manga (con nombre, te deja elegir)")
        s.add_argument("--idioma", nargs="+", default=["es-la", "es"],
                       help="[mangadex] idiomas de traducción, por prioridad (def: es-la es)")
        s.add_argument("--capitulos", dest="rango_cap", type=parse_rango, help="ej. 1-20, 5, 30-")
        s.add_argument("--fin-volumenes", help="último capítulo de cada volumen, ej. 8,16,24,31 (para fuentes sin volúmenes; reemplaza los de la fuente)")
        if nombre == "descargar":
            s.add_argument("--volumenes", dest="rango_vol", type=parse_rango, help="ej. 1-3, 2, 4-")
            s.add_argument("--salida", default="descargas", help="carpeta de salida (def: descargas)")
            s.add_argument("--titulo", help="nombre a usar en los archivos")
            s.add_argument("--un-archivo", action="store_true", help="todo en un solo CBZ")
            s.add_argument("--separador", action="store_true", help="insertar página 'Fin del capítulo'")
            s.add_argument("--quitar-ultima", action="store_true", help="quitar última página de cada capítulo (créditos)")
            s.add_argument("--ahorro", action="store_true", help="[mangadex] imágenes comprimidas (data-saver)")
            s.add_argument("--sobrescribir", action="store_true")
            s.add_argument("--hilos", type=int, default=8,
                           help="descargas de páginas en paralelo (def: 8; bájalo si la fuente da errores)")

    if len(sys.argv) == 1:
        from interactivo import interactivo
        return interactivo()

    opts = p.parse_args()
    if opts.cmd == "fuentes":
        for n, c in FUENTES.items():
            print(f"  {n:9s} {c.descripcion}")
        return
    fuente = FUENTES[opts.fuente](getattr(opts, "hilos", 8))
    try:
        {"buscar": cmd_buscar, "info": cmd_info, "descargar": cmd_descargar}[opts.cmd](fuente, opts)
    except KeyboardInterrupt:
        sys.exit("\nInterrumpido.")
    except requests.HTTPError as e:
        sys.exit(f"Error HTTP: {e}")


if __name__ == "__main__":
    main()
