"""Con un partido repetido no se publica: el comando, el workflow y la tarea local.

El paso del workflow y el script se corren de verdad, sin red: `uv` es uno de prueba que
solo sabe correr `notificador duplicates`, y el script sube a un `origin` local. Como
ahí manda el reloj real, sus partidos se fechan desde hoy.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from conftest import AHORA, RAIZ
from notificador import cli, db, fechas
from test_partidos_repetidos import dia, espn, guardar, river

runner = CliRunner()
ENV = {"COLUMNS": "80", "TERM": "dumb", "NO_COLOR": "1"}


def crear_base(ruta: Path, venue, *items) -> None:
    """Cada ítem como un evento propio, sin unir: así queda una base repetida."""
    conn = db.conectar(ruta)
    for item in items:
        guardar(conn, venue, item)
    conn.commit()
    conn.close()


def pares(base) -> dict[str, list]:
    return {
        "repetida": [river(base, "Unión"), espn(base + timedelta(days=1), "Unión (Santa Fe)")],
        "dudosa": [river(base, "Banfield"), espn(base + timedelta(days=1), "Platense")],
        "sana": [river(base, "Banfield"), espn(base + timedelta(days=8), "Platense")],
    }


# ------------------------------------------------------------------ el comando


@pytest.fixture
def entorno(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # para que no se lea un .env del proyecto
    ruta = tmp_path / "freno.db"
    monkeypatch.setenv("DB_PATH", str(ruta))
    monkeypatch.setenv("VENUES_PATH", str(RAIZ / "venues.yaml"))
    monkeypatch.setattr(fechas, "ahora_local", lambda: AHORA)
    return ruta


@pytest.mark.parametrize(
    "caso,codigo,rotulo", [("repetida", 6, "Repetido: "), ("dudosa", 0, "Dudoso: ")]
)
def test_duplicates_muestra_cada_par_en_un_renglon(entorno, venue, caso, codigo, rotulo):
    a, b = pares(dia(3, 20))[caso]
    crear_base(entorno, venue, a, b)
    r = runner.invoke(cli.app, ["duplicates"], env=ENV)
    assert r.exit_code == codigo, r.output
    (linea,) = r.output.splitlines()
    assert linea == (
        f"{rotulo}«{a.titulo}», sáb 20/03/2027 (hora a confirmar), evento 1 / "
        f"«{b.titulo}», dom 21/03/2027 (hora a confirmar), evento 2"
    )


def test_duplicates_sin_nada_sale_0(entorno, venue):
    crear_base(entorno, venue, *pares(dia(3, 20))["sana"])
    r = runner.invoke(cli.app, ["duplicates"], env=ENV)
    assert r.exit_code == 0, r.output
    assert "No hay partidos repetidos ni dudosos." in r.output


# ------------------------------------------------------------------ el workflow


def workflow() -> dict:
    ruta = RAIZ / ".github" / "workflows" / "actualizar.yml"
    return yaml.safe_load(ruta.read_text(encoding="utf-8"))


def uv_de_prueba(carpeta: Path) -> Path:
    """Un `uv` que corre `duplicates` con este Python; `update` no hace nada."""
    carpeta.mkdir()
    uv = carpeta / "uv"
    uv.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        '  *"notificador update"*) exit 0 ;;\n'
        f'  *"notificador duplicates"*) exec {shlex.quote(sys.executable)} '
        "-m notificador.cli duplicates ;;\n"
        "esac\n"
        "exit 99\n",
        encoding="utf-8",
    )
    uv.chmod(0o755)
    return carpeta


def entorno_limpio(**variables: str) -> dict[str, str]:
    """El entorno para un subproceso: sin la configuración de quien corre las pruebas."""
    env = {k: v for k, v in os.environ.items() if k not in ("DB_PATH", "NOTIFICADOR_REGISTRO")}
    env.update(VENUES_PATH=str(RAIZ / "venues.yaml"), NO_COLOR="1", **variables)
    return env


def correr_bloque(bloque: str, carpeta: Path, env: dict[str, str]) -> subprocess.CompletedProcess:
    """Como `shell: bash` en GitHub Actions."""
    script = carpeta / "paso.sh"
    script.write_text(bloque, encoding="utf-8")
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", str(script)],
        cwd=carpeta,
        env=env,
        capture_output=True,
        text=True,
    )


@pytest.mark.parametrize("caso,codigo", [("repetida", 6), ("dudosa", 0), ("sana", 0)])
def test_paso_del_workflow(tmp_path, venue, caso, codigo):
    crear_base(tmp_path / "paso.db", venue, *pares(fechas.ahora_local() + timedelta(days=30))[caso])
    (paso,) = [p for p in workflow()["jobs"]["actualizar"]["steps"] if p.get("id") == "repetidos"]
    salida = tmp_path / "github_output"
    env = entorno_limpio(DB_PATH=str(tmp_path / "paso.db"), GITHUB_OUTPUT=str(salida))
    env["PATH"] = f"{uv_de_prueba(tmp_path / 'bin')}{os.pathsep}{env['PATH']}"

    r = correr_bloque(paso["run"], tmp_path, env)

    assert r.returncode == codigo, r.stdout + r.stderr
    assert salida.read_text() == f"codigo={codigo}\n"
    assert ("::error title=Partidos repetidos::" in r.stdout) == (caso == "repetida")
    assert ("::warning title=Partidos dudosos::«River Plate" in r.stdout) == (caso == "dudosa")


def test_el_workflow_no_exporta_y_avisa(tmp_path):
    jobs = workflow()["jobs"]
    pasos = jobs["actualizar"]["steps"]
    ids = [p.get("id") for p in pasos]
    exportar = next(i for i, p in enumerate(pasos) if "export-ics" in p.get("run", ""))
    assert ids.index("codigo") < ids.index("repetidos") < exportar
    # sin `if`, los pasos que siguen a uno que falló no corren
    assert all("if" not in p for p in pasos[ids.index("repetidos") :])
    assert jobs["actualizar"]["outputs"]["repetidos"] == "${{ steps.repetidos.outputs.codigo }}"

    (paso,) = jobs["avisar"]["steps"]
    assert paso["env"]["REPETIDOS"] == "${{ needs.actualizar.outputs.repetidos }}"
    env = entorno_limpio(CODIGO="0", PAGINA="skipped", PUBLICADA="", REPETIDOS="6")
    r = correr_bloque(paso["run"], tmp_path, env)
    assert r.returncode == 0, r.stderr
    assert "::warning title=Partidos repetidos::" in r.stdout


# ------------------------------------------------------------------ la tarea local


def git(*argumentos: str, cwd: Path) -> str:
    r = subprocess.run(
        ["git", "-c", "user.name=prueba", "-c", "user.email=prueba@ejemplo.invalid",
         "-c", "commit.gpgsign=false", *argumentos],
        cwd=cwd,
        env=dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1"),
        check=True,
        capture_output=True,
        text=True,
    )
    return r.stdout.strip()


@pytest.mark.parametrize("caso,codigo", [("repetida", 6), ("sana", 0)])
def test_la_tarea_local_no_sube_una_base_repetida(tmp_path, venue, caso, codigo):
    faltan = [h for h in ("bash", "git", "gh", "sqlite3") if shutil.which(h) is None]
    if faltan:
        pytest.skip(f"el script exige herramientas que no están: {', '.join(faltan)}")

    origen, semilla, copia = tmp_path / "origen.git", tmp_path / "semilla", tmp_path / "copia"
    git("init", "-q", "--bare", str(origen), cwd=tmp_path)
    git("init", "-q", "-b", "estado", str(semilla), cwd=tmp_path)
    crear_base(semilla / "notificador.db", venue, *pares(fechas.ahora_local() + timedelta(days=30))[caso])
    git("add", "-f", "notificador.db", cwd=semilla)
    git("commit", "-qm", "base", cwd=semilla)
    git("push", "-q", str(origen), "estado", cwd=semilla)
    antes = git("rev-parse", "estado", cwd=origen)

    git("init", "-q", str(copia), cwd=tmp_path)
    git("remote", "add", "origin", str(origen), cwd=copia)
    (copia / "scripts").mkdir()
    for nombre in ("sincronizar_local.sh", "auditar_secretos.sh"):
        shutil.copy2(RAIZ / "scripts" / nombre, copia / "scripts" / nombre)
    # El script antepone carpetas del sistema al PATH: el `uv` de prueba va delante.
    script = copia / "scripts" / "sincronizar_local.sh"
    texto = script.read_text(encoding="utf-8")
    assert 'PATH="/opt/homebrew/bin:' in texto
    carpeta_uv = shlex.quote(str(uv_de_prueba(tmp_path / "bin")))
    script.write_text(
        texto.replace('PATH="/opt/homebrew/bin:', f'PATH={carpeta_uv}:"/opt/homebrew/bin:', 1),
        encoding="utf-8",
    )

    r = subprocess.run(
        ["bash", str(script), "--sin-publicar"],
        cwd=copia,
        env=entorno_limpio(
            NOTIFICADOR_ESPERA_RED="0", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1"
        ),
        capture_output=True,
        text=True,
    )

    assert r.returncode == codigo, r.stdout + r.stderr
    assert (git("rev-parse", "estado", cwd=origen) == antes) == (caso == "repetida")
    if caso == "repetida":
        assert "Repetido: «River Plate vs Unión»" in r.stdout
        assert "no se sube nada" in r.stderr
