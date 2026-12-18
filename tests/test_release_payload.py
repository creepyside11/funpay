"""Smoke-test the files the production Dockerfile actually copies, in isolation."""
from pathlib import Path
import shlex
import shutil
import subprocess
import sys


def test_container_source_payload_imports_entrypoint_and_contains_browser_scripts(tmp_path):
    root = Path(__file__).resolve().parents[1]
    definition = (root / "Dockerfile").read_text().replace("\\\n", " ")
    for directive in definition.splitlines():
        if not directive.lstrip().startswith("COPY "):
            continue
        _, *sources, destination = shlex.split(directive)
        assert not destination.startswith("/") and ".." not in Path(destination).parts
        for raw in sources:
            source = (root / raw).resolve()
            assert source.is_relative_to(root) and source.exists()
            dest = tmp_path / destination
            if destination.endswith(("/", ".")):
                dest = dest / source.name
            if source.is_dir():
                shutil.copytree(source, dest, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__","*.pyc"))
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, dest)
    script = """
import sys
from pathlib import Path
from urllib.parse import urlsplit
sys.path.insert(0,sys.argv[1])
import run_bot, bot, miniapp_server, miniapp_plugin_pins, miniapp_team_orders, miniapp_catalog
import miniapp_agent, miniapp_agent_actions
from ready_plugins import AutoSmm, auto_smm_order
from FunPayAPI.common import chat_targets, order_evidence
from bs4 import BeautifulSoup
root=Path(sys.argv[1])
for module in (run_bot,bot,miniapp_server,miniapp_plugin_pins,miniapp_team_orders,miniapp_catalog,miniapp_agent,miniapp_agent_actions,AutoSmm,auto_smm_order,chat_targets,order_evidence):
    assert Path(module.__file__).is_relative_to(root), module.__name__
soup=BeautifulSoup((root/'miniapp/index.html').read_text(),'html.parser')
for attr in [c.get('src') or c.get('href') for c in soup.select('script[src], link[href]')]:
    if attr.startswith('/miniapp/'):
        assert (root/urlsplit(attr).path[1:]).is_file(), attr
"""
    subprocess.run([sys.executable,"-I","-B","-c",script,str(tmp_path)],cwd=tmp_path,check=True)
