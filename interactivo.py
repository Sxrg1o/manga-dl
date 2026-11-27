"""Modo interactivo de manga-dl: menús con flechas en vez de escribir comandos.

Se abre al ejecutar `manga-dl` sin argumentos (o `python manga_dl.py`).
Reutiliza las fuentes y la descarga de manga_dl.py.
"""
from __future__ import annotations

import argparse
from pathlib import Path

import questionary
import requests
from questionary import Choice, Separator
from rich.console import Console
from rich.panel import Panel
from rich.progress import BarColumn, MofNCompleteColumn, Progress, SpinnerColumn, TextColumn, TimeElapsedColumn
from rich.table import Table

import manga_dl as md

console = Console()
ESTILO = questionary.Style([
    ("qmark", "fg:#e5c07b bold"), ("question", "bold"), ("pointer", "fg:#61afef bold"),
    ("highlighted", "fg:#61afef bold"), ("selected", "fg:#98c379"), ("answer", "fg:#98c379 bold"),
])
VOLVER = "__volver__"


class Volver(Exception):
    """El usuario canceló (Esc / Ctrl+C) o eligió volver: regresar al menú principal."""


def preguntar(q):
    r = q.ask()
    if r is None or r == VOLVER:
        raise Volver
    return r


def opts_base(**kw) -> argparse.Namespace:
    base = dict(id="", idioma=["es-la", "es"], rango_cap=None, rango_vol=None, fin_volumenes=None,
                salida="descargas", titulo=None, un_archivo=False, separador=False, quitar_ultima=False,
                ahorro=False, sobrescribir=False, hilos=8)
    base.update(kw)
    return argparse.Namespace(**base)


def elegir_fuente() -> md.Fuente:
    nombre = preguntar(questionary.select(
        "Fuente:", style=ESTILO,
        choices=[Choice(f"{n:9s} {c.descripcion}", n) for n, c in md.FUENTES.items()]
                + [Separator(), Choice("← Volver", VOLVER)]))
    return md.FUENTES[nombre]()


def elegir_manga(f: md.Fuente) -> str:
    busca = isinstance(f, (md.MangaDex, md.InManga))
    while True:
        texto = preguntar(questionary.text(
            "Nombre del manga (o ID / URL):" if busca else "ID o URL del manga:",
            style=ESTILO, validate=lambda t: bool(t.strip()) or "Escribe algo")).strip()
        if not busca or md.UUID_RE.search(texto) or texto.startswith("http"):
            return texto
        with console.status(f"Buscando «{texto}» en {f.nombre}…"):
            res = f.buscar(texto)
        if not res:
            console.print("[yellow]Sin resultados, prueba otro nombre.[/]")
            continue
        r = preguntar(questionary.select(
            f"{len(res)} resultados:", style=ESTILO,
            choices=[Choice(t, i) for i, t in res] + [Separator(), Choice("↺ Buscar otro", "otra"),
                                                      Choice("← Volver al menú", VOLVER)]))
        if r != "otra":
            return r


def elegir_idioma() -> list[str]:
    return preguntar(questionary.select("Idioma de la traducción:", style=ESTILO, choices=[
        Choice("Español latino, y si no hay, de España", ["es-la", "es"]),
        Choice("Solo español latino", ["es-la"]),
        Choice("Solo español de España", ["es"]),
        Choice("Inglés", ["en"]),
    ]))


def tabla_volumenes(m: md.Manga) -> None:
    t = Table(title=f"{m.titulo} — {len(m.capitulos)} capítulos", title_style="bold")
    t.add_column("Volumen", justify="right")
    t.add_column("Capítulos", justify="right")
    t.add_column("Rango")
    for vol, caps in md.agrupar(m.capitulos).items():
        t.add_row("—" if vol == md.SIN_VOLUMEN else vol, str(len(caps)),
                  f"{caps[0].etiqueta.split()[-1]} – {caps[-1].etiqueta.split()[-1]}")
    console.print(t)


def elegir_agrupacion(m: md.Manga) -> bool:
    """Ajusta los volúmenes del manga. Devuelve True si todo va en un solo archivo."""
    tiene_vols = any(c.volumen != md.SIN_VOLUMEN for c in m.capitulos)
    opciones = ([Choice("Usar los volúmenes de la fuente", "fuente")] if tiene_vols else []) + [
        Choice("Indicar el último capítulo de cada volumen (ej. 8,16,24)", "fines"),
        Choice("Agrupar cada N capítulos", "cada"),
        Choice("Todo en un solo archivo", "uno"),
    ]
    if not tiene_vols:
        console.print("[dim]Esta fuente no trae volúmenes: elige cómo agruparlos.[/]")
    modo = preguntar(questionary.select("¿Cómo agrupar en volúmenes?", style=ESTILO, choices=opciones))
    if modo == "fines":
        txt = preguntar(questionary.text(
            "Último capítulo de cada volumen, separados por comas:", style=ESTILO,
            validate=lambda t: all(x.strip().replace(".", "", 1).isdigit() for x in t.split(",")) or "Ej: 8,16,24"))
        md.asignar_volumenes(m, [float(x) for x in txt.split(",")])
    elif modo == "cada":
        n = int(preguntar(questionary.text("Capítulos por volumen:", default="10", style=ESTILO,
                                           validate=lambda t: (t.isdigit() and int(t) > 0) or "Número > 0")))
        for i, c in enumerate(m.capitulos):
            c.volumen = str(i // n + 1)
    if modo != "fuente" and modo != "uno":
        tabla_volumenes(m)
    return modo == "uno"


def elegir_capitulos(m: md.Manga, un_archivo: bool) -> list[md.Capitulo]:
    if un_archivo:
        rango = preguntar(questionary.text(
            "Rango de capítulos (ej. 1-20, 30-; vacío = todos):", style=ESTILO,
            validate=lambda t: not t.strip() or _rango_ok(t) or "Formato: 5, 1-20 o 30-"))
        r = md.parse_rango(rango.strip() or None)
        return [c for c in m.capitulos if md.en_rango(c.numero, r)]
    grupos = md.agrupar(m.capitulos)
    choices = [Choice(f"{'Sin volumen' if v == md.SIN_VOLUMEN else 'Volumen ' + v:<14}"
                      f"{len(cs):>4} caps  ({cs[0].etiqueta.split()[-1]} – {cs[-1].etiqueta.split()[-1]})", v)
               for v, cs in grupos.items()]
    vols = preguntar(questionary.checkbox(
        "Volúmenes a descargar (espacio = marcar, a = todos, Enter = continuar):", style=ESTILO,
        choices=choices, validate=lambda x: bool(x) or "Marca al menos uno"))
    return [c for v in vols for c in grupos[v]]


def _rango_ok(t: str) -> bool:
    try:
        md.parse_rango(t.strip())
        return True
    except ValueError:
        return False


def elegir_opciones(f: md.Fuente, m: md.Manga, opts: argparse.Namespace) -> None:
    choices = [
        Choice("Página separadora «Fin del capítulo»", "separador"),
        Choice("Quitar la última página de cada capítulo (créditos del fansub)", "quitar_ultima"),
        Choice("Sobrescribir archivos que ya existan", "sobrescribir"),
    ]
    if isinstance(f, md.MangaDex):
        choices.insert(2, Choice("Imágenes comprimidas (más ligero, menos calidad)", "ahorro"))
    for o in preguntar(questionary.checkbox("Opciones (Enter para ninguna):", style=ESTILO, choices=choices)):
        setattr(opts, o, True)
    opts.salida = preguntar(questionary.path("Carpeta de salida:", default=opts.salida,
                                             only_directories=True, style=ESTILO)).strip() or "descargas"
    opts.titulo = preguntar(questionary.text("Nombre de los archivos:", default=md.limpio(m.titulo),
                                             style=ESTILO)).strip() or md.limpio(m.titulo)


def descargar(f: md.Fuente, m: md.Manga, caps: list[md.Capitulo], opts: argparse.Namespace) -> None:
    titulo = md.limpio(opts.titulo)
    if isinstance(f, md.MangaDex):
        f.ahorro = opts.ahorro
    progreso = Progress(SpinnerColumn(), TextColumn("[bold]{task.description}"), BarColumn(),
                        MofNCompleteColumn(), TextColumn("caps"), TimeElapsedColumn(), console=console)
    with progreso:
        total = progreso.add_task("Total", total=len(caps))
        vol_task = {"id": None}

        def al_volumen(nombre, vcaps):
            if vol_task["id"] is not None:
                progreso.remove_task(vol_task["id"])
            vol_task["id"] = progreso.add_task(nombre, total=len(vcaps))

        def al_capitulo(cap, paginas):
            progreso.advance(total)
            if vol_task["id"] is not None:
                progreso.advance(vol_task["id"])
            if paginas:
                progreso.console.print(f"  [green]✓[/] {cap.etiqueta} [dim]({paginas} págs.)[/]")

        md.descargar_capitulos(f, m, caps, titulo, opts, al_volumen, al_capitulo)
    console.print(Panel(f"Listo: [bold]{(Path(opts.salida) / titulo).resolve()}[/]", border_style="green"))


def flujo_descarga() -> None:
    f = elegir_fuente()
    ident = elegir_manga(f)
    opts = opts_base(id=ident)
    if isinstance(f, md.MangaDex):
        opts.idioma = elegir_idioma()
    with console.status("Cargando capítulos…"):
        m = md.cargar_manga(f, opts)
    tabla_volumenes(m)
    un_archivo = elegir_agrupacion(m)
    opts.un_archivo = un_archivo
    caps = elegir_capitulos(m, un_archivo)
    if not caps:
        console.print("[yellow]Ningún capítulo seleccionado.[/]")
        return
    elegir_opciones(f, m, opts)
    vols = 1 if un_archivo else len(md.agrupar(caps))
    if not preguntar(questionary.confirm(
            f"Descargar {len(caps)} capítulos en {vols} archivo(s) en {opts.salida}/{md.limpio(opts.titulo)}/?",
            default=True, style=ESTILO)):
        return
    descargar(f, m, caps, opts)


def interactivo() -> None:
    console.print(Panel.fit("[bold]manga-dl[/]  ·  descarga mangas en CBZ por volumen\n"
                            "[dim]↑↓ moverse · Enter elegir · Ctrl+C volver al menú[/]", border_style="blue"))
    while True:
        try:
            accion = questionary.select("¿Qué quieres hacer?", style=ESTILO, choices=[
                Choice("Descargar un manga", "descargar"), Choice("Salir", "salir")]).ask()
        except KeyboardInterrupt:
            accion = None
        if accion in (None, "salir"):
            console.print("¡Hasta luego!")
            return
        try:
            flujo_descarga()
        except Volver:
            console.print("[dim]Cancelado.[/]")
        except KeyboardInterrupt:
            console.print("\n[yellow]Descarga interrumpida.[/] Los volúmenes terminados se conservan; "
                          "el que estaba a medias queda como .cbz.part.")
        except SystemExit as e:
            if e.code not in (None, 0):
                console.print(f"[red]{e.code}[/]")
        except requests.RequestException as e:
            console.print(f"[red]Error de red:[/] {e}")
        console.print()


if __name__ == "__main__":
    interactivo()
