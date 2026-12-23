"""Python aislado y paquetes locales para proyectos de TurboPy."""
from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
import urllib.request


class PythonRuntime:
    """Gestiona el runtime y los paquetes junto a la instalacion de TurboPy."""

    DOWNLOADS_URL = "https://www.python.org/downloads/windows/"

    def __init__(self, executable: str, libraries_dir: str):
        self.executable = os.path.abspath(executable)
        self.python_dir = os.path.dirname(self.executable)
        self.libraries_dir = os.path.abspath(libraries_dir)
        self.app_dir = os.path.dirname(self.python_dir)

    def _installer_suffix(self) -> str:
        machine = platform.machine().lower()
        if machine in {"amd64", "x86_64"}:
            return "-amd64"
        if machine in {"arm64", "aarch64"}:
            return "-arm64"
        if machine in {"x86", "i386", "i686"}:
            return ""
        raise RuntimeError(f"Arquitectura de Windows no compatible: {machine}")

    def ensure_installed(self) -> str:
        """Descarga e instala la ultima version estable de Python para Windows."""
        if os.name != "nt":
            raise RuntimeError(
                "La instalacion automatica del Python independiente solo esta "
                "disponible en Windows."
            )

        os.makedirs(self.libraries_dir, exist_ok=True)
        if os.path.isfile(self.executable):
            return self._python_version()

        suffix = self._installer_suffix()
        with urllib.request.urlopen(self.DOWNLOADS_URL, timeout=30) as response:
            page = response.read().decode("utf-8", errors="replace")
        versions = re.findall(
            rf"python-(\d+\.\d+\.\d+){re.escape(suffix)}\.exe", page,
            flags=re.IGNORECASE,
        )
        if not versions:
            raise RuntimeError("No se encontro un instalador estable de Python.")
        version = max((tuple(map(int, item.split("."))), item)
                      for item in set(versions))[1]
        installer_url = (
            f"https://www.python.org/ftp/python/{version}/"
            f"python-{version}{suffix}.exe"
        )

        fd, installer_path = tempfile.mkstemp(suffix=".exe")
        os.close(fd)
        try:
            with urllib.request.urlopen(installer_url, timeout=60) as response:
                with open(installer_path, "wb") as installer:
                    shutil.copyfileobj(response, installer)

            os.makedirs(self.python_dir, exist_ok=True)
            result = subprocess.run(
                [
                    installer_path, "/quiet", "InstallAllUsers=0",
                    f"TargetDir={self.python_dir}", "Include_pip=1",
                    "Include_tcltk=1", "Include_test=0", "Include_doc=0",
                    "Include_launcher=0", "PrependPath=0", "Shortcuts=0",
                    "AssociateFiles=0",
                ],
                capture_output=True, text=True, timeout=600, check=False,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            if result.returncode not in (0, 3010) or not os.path.isfile(self.executable):
                detail = (result.stderr or result.stdout).strip()
                raise RuntimeError(
                    "No se pudo instalar Python en la carpeta de TurboPy."
                    + (f"\n{detail}" if detail else "")
                )
        finally:
            try:
                os.remove(installer_path)
            except OSError:
                pass

        return self._python_version()

    def _environment(self, working_directory: str | None = None) -> dict[str, str]:
        env = os.environ.copy()
        for key in ("PYTHONHOME", "PYTHONPATH", "PYTHONUSERBASE",
                    "PYTHONSTARTUP", "VIRTUAL_ENV"):
            env.pop(key, None)
        import_paths = [self.libraries_dir]
        if working_directory:
            import_paths.append(os.path.abspath(working_directory))
        env["PYTHONPATH"] = os.pathsep.join(import_paths)
        env["PYTHONNOUSERSITE"] = "1"
        env["PATH"] = self.python_dir + os.pathsep + env.get("PATH", "")
        return env

    def _run_python(self, args: list[str], timeout: int = 600):
        return subprocess.run(
            [self.executable, *args], cwd=self.app_dir,
            env=self._environment(), stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, encoding="utf-8",
            errors="replace", timeout=timeout, check=False,
            creationflags=(subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0),
        )

    def _python_version(self) -> str:
        result = self._run_python(
            ["-c", "import platform; print(platform.python_version())"], timeout=30
        )
        if result.returncode:
            raise RuntimeError(result.stdout.strip() or "Python no pudo iniciarse.")
        return result.stdout.strip()

    def run_script(self, script_path: str,
                   working_directory: str | None = None) -> tuple[int, str]:
        if not os.path.isfile(self.executable):
            raise RuntimeError("Python de TurboPy todavia no esta instalado.")
        cwd = os.path.abspath(working_directory or os.path.dirname(script_path))
        result = subprocess.run(
            [self.executable, "-u", os.path.abspath(script_path)], cwd=cwd,
            env=self._environment(cwd), stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, encoding="utf-8",
            errors="replace", timeout=86400, check=False,
        )
        return result.returncode, result.stdout

    def start_script(self, script_path: str,
                     working_directory: str | None = None,
                     hide_window: bool = False) -> subprocess.Popen:
        """Inicia un programa con entrada/salida conectadas a la consola del editor."""
        if not os.path.isfile(self.executable):
            raise RuntimeError("Python de TurboPy todavia no esta instalado.")
        cwd = os.path.abspath(working_directory or os.path.dirname(script_path))
        return subprocess.Popen(
            [self.executable, "-u", os.path.abspath(script_path)],
            cwd=cwd, env=self._environment(cwd),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, encoding="utf-8",
            errors="replace", bufsize=1,
            creationflags=(subprocess.CREATE_NO_WINDOW
                           if hide_window and os.name == "nt" else 0),
        )

    def list_packages(self) -> list[dict[str, str]]:
        os.makedirs(self.libraries_dir, exist_ok=True)
        result = self._run_python(
            ["-m", "pip", "list", "--path", self.libraries_dir,
             "--format=json", "--disable-pip-version-check"], timeout=120,
        )
        if result.returncode:
            raise RuntimeError(result.stdout.strip() or "No se pudieron listar los paquetes.")
        return json.loads(result.stdout)

    def missing_imports(self, modules: list[str]) -> list[str]:
        """Comprueba qué módulos están disponibles dentro de librerias/."""
        if not modules:
            return []
        script = (
            "import importlib.util, json, os, sys\n"
            "root = os.path.normcase(os.path.abspath(sys.argv[1]))\n"
            "modules = json.loads(sys.argv[2])\n"
            "def is_managed(spec):\n"
            "    if spec is None: return False\n"
            "    paths = ([spec.origin] if spec.origin else [])\n"
            "    paths.extend(spec.submodule_search_locations or [])\n"
            "    for path in paths:\n"
            "        try:\n"
            "            if os.path.commonpath((root, os.path.normcase(os.path.abspath(path)))) == root:\n"
            "                return True\n"
            "        except (OSError, ValueError):\n"
            "            pass\n"
            "    return False\n"
            "missing = []\n"
            "for name in modules:\n"
            "    try: spec = importlib.util.find_spec(name)\n"
            "    except (ImportError, ValueError): spec = None\n"
            "    if not is_managed(spec): missing.append(name)\n"
            "print(json.dumps(missing))\n"
        )
        result = self._run_python(
            ["-c", script, self.libraries_dir, json.dumps(modules)], timeout=120,
        )
        if result.returncode:
            raise RuntimeError(result.stdout.strip() or "No se pudieron comprobar las dependencias.")
        return json.loads(result.stdout)

    def install_package(self, package: str) -> str:
        package = package.strip()
        if not package or package.startswith("-"):
            raise ValueError("Indica un nombre de paquete valido.")
        os.makedirs(self.libraries_dir, exist_ok=True)
        result = self._run_python(
            ["-m", "pip", "install", "--target", self.libraries_dir,
             "--disable-pip-version-check", "--progress-bar", "off", package],
            timeout=1800,
        )
        if result.returncode:
            raise RuntimeError(result.stdout.strip() or "No se pudo instalar el paquete.")
        return result.stdout

    def uninstall_package(self, package: str) -> str:
        installed = self.list_packages()
        match = next((item["name"] for item in installed
                      if item["name"].casefold() == package.casefold()), None)
        if match is None:
            raise ValueError("El paquete ya no esta instalado en este proyecto.")
        result = self._run_python(
            ["-m", "pip", "uninstall", "--yes", "--disable-pip-version-check", match],
            timeout=300,
        )
        if result.returncode:
            raise RuntimeError(result.stdout.strip() or "No se pudo desinstalar el paquete.")
        return result.stdout
