"""Latido «Código en ejecución»: no es falsa alarma reiniciar DESPUÉS de modificar el código, aunque el commit sea posterior
(caso real del 20-nov-2026: celery, portal-api y telegram-polling se reiniciaron antes de registrar el commit)."""
import subprocess
from datetime import datetime, timedelta

from domain.services import latidos_service as ls


def _repo(ruta):
    subprocess.run(["git", "init", "-q"], cwd=ruta, check=True)
    (ruta / "a.py").write_text("x = 1\n")
    subprocess.run(["git", "add", "a.py"], cwd=ruta, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "c"], cwd=ruta, check=True)


def test_codigo_anterior_al_arranque_no_es_codigo_viejo(tmp_path, monkeypatch):
    _repo(tmp_path)
    monkeypatch.setattr(ls, "RAIZ", tmp_path)
    mtime = datetime.fromtimestamp((tmp_path / "a.py").stat().st_mtime)
    assert ls._codigo_modificado_despues(mtime + timedelta(hours=1)) is False


def test_codigo_modificado_despues_del_arranque_si_es_codigo_viejo(tmp_path, monkeypatch):
    _repo(tmp_path)
    monkeypatch.setattr(ls, "RAIZ", tmp_path)
    mtime = datetime.fromtimestamp((tmp_path / "a.py").stat().st_mtime)
    assert ls._codigo_modificado_despues(mtime - timedelta(hours=1)) is True


def test_si_no_se_puede_comprobar_se_mantiene_el_aviso(tmp_path, monkeypatch):
    monkeypatch.setattr(ls, "RAIZ", tmp_path)  # carpeta sin repositorio git
    assert ls._codigo_modificado_despues(datetime.now()) is True
