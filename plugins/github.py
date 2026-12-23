# -*- coding: utf-8 -*-
"""Panel emergente para gestionar el repositorio GitHub del proyecto."""

import os
import queue
import re
import subprocess
import threading


_api = None
_dialog = None
_close_dialog = None
_clone_active = False


class GitCommandError(RuntimeError):
    pass


def _run_silently(command, cwd, timeout, *, env=None):
    """Ejecuta herramientas de consola sin crear una ventana en Windows."""
    return subprocess.run(
        command, cwd=cwd, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=timeout, check=False,
        shell=False, env=env,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _git(repo, *args, timeout=45):
    """Ejecuta Git sin shell y devuelve su salida, mostrando errores legibles."""
    try:
        env = os.environ.copy()
        env["GIT_TERMINAL_PROMPT"] = "0"
        result = _run_silently(["git", *args], repo, timeout, env=env)
    except FileNotFoundError as exc:
        raise GitCommandError("No se encontró Git. Instala Git y reinicia TurboPy.") from exc
    except subprocess.TimeoutExpired as exc:
        raise GitCommandError(f"Git agotó el tiempo de espera ({timeout} segundos).") from exc

    output = (result.stdout or "").strip()
    error = (result.stderr or "").strip()
    if result.returncode:
        raise GitCommandError(error or output or "El comando Git ha fallado.")
    return output


def _gh(repo, *args):
    try:
        result = _run_silently(["gh", *args], repo, 90)
    except FileNotFoundError as exc:
        raise GitCommandError(
            "No se encontró GitHub CLI (gh). Instálalo y ejecuta `gh auth login`.") from exc
    except subprocess.TimeoutExpired as exc:
        raise GitCommandError("GitHub CLI agotó el tiempo de espera (90 segundos).") from exc

    output = (result.stdout or "").strip()
    error = (result.stderr or "").strip()
    if result.returncode:
        raise GitCommandError(error or output or "GitHub CLI ha fallado.")
    return output


def _validate_repository_name(name):
    parts = name.split("/")
    if (len(parts) not in {1, 2}
            or any(part in {".", ".."}
                   or not re.fullmatch(r"[A-Za-z0-9._-]+", part)
                   or part.startswith("-")
                   for part in parts)):
        raise GitCommandError(
            "Nombre no válido. Usa `repositorio` o `usuario/repositorio` "
            "sin espacios.")


def _repository_name_from_url(remote):
    """Valida una URL HTTPS/SSH de GitHub y extrae owner/repository."""
    from urllib.parse import urlparse

    if remote.startswith("git@github.com:"):
        path = remote[len("git@github.com:"):]
    else:
        try:
            parsed = urlparse(remote)
        except ValueError as exc:
            raise GitCommandError("La URL del repositorio no es válida.") from exc
        if (parsed.scheme not in {"https", "ssh"}
                or parsed.hostname != "github.com"
                or parsed.query or parsed.fragment):
            raise GitCommandError(
                "Usa una URL HTTPS o SSH de github.com, por ejemplo "
                "https://github.com/usuario/repositorio.git.")
        if parsed.scheme == "https" and (parsed.username or parsed.password):
            raise GitCommandError("No incluyas credenciales ni tokens dentro de la URL.")
        if parsed.scheme == "ssh" and (parsed.username != "git" or parsed.password):
            raise GitCommandError(
                "Las URL SSH de GitHub deben usar `git` y no incluir contraseñas.")
        path = parsed.path.lstrip("/")

    name = path.removesuffix(".git").strip("/")
    _validate_repository_name(name)
    if len(name.split("/")) != 2:
        raise GitCommandError("La URL debe identificar un repositorio: usuario/repositorio.")
    return name.rsplit("/", 1)[-1]


def _clone_repository(remote, parent):
    """Clona el repositorio en una carpeta nueva bajo `parent`."""
    name = _repository_name_from_url(remote)
    parent = os.path.abspath(parent)
    if not os.path.isdir(parent):
        raise GitCommandError("La carpeta de destino ya no existe.")
    destination = os.path.join(parent, name)
    if os.path.exists(destination):
        raise GitCommandError(
            f"Ya existe la carpeta de destino «{destination}»; elige otra ubicación.")
    _git(parent, "clone", "--", remote, destination, timeout=600)
    return destination


def _publish_project(repo, name, private):
    """Inicializa el proyecto si hace falta y lo publica con GitHub CLI."""
    _validate_repository_name(name)
    try:
        _gh(repo, "auth", "status")
    except GitCommandError as exc:
        if "No se encontró GitHub CLI" in str(exc):
            raise
        raise GitCommandError(
            f"GitHub CLI no está autenticado. Ejecuta `gh auth login`.\n{exc}") from exc

    try:
        root = _git(repo, "rev-parse", "--show-toplevel")
        is_repository = True
    except GitCommandError as exc:
        if "No se encontró Git." in str(exc):
            raise
        root = os.path.abspath(repo)
        is_repository = False

    if not is_repository:
        _git(root, "init", "--initial-branch=main")

    try:
        remote = _git(root, "remote", "get-url", "origin")
    except GitCommandError:
        remote = ""
    if remote:
        raise GitCommandError(
            "Este proyecto ya tiene un remoto origin. Usa el botón Push para subir cambios.")

    try:
        _git(root, "rev-parse", "--verify", "HEAD")
        has_commit = True
    except GitCommandError:
        has_commit = False

    if not has_commit:
        _git(root, "add", "--all")
        staged = _git(root, "status", "--porcelain")
        if not staged:
            raise GitCommandError("No hay archivos para subir; el proyecto está vacío o todo está ignorado.")
        _git(root, "commit", "-m", "Initial commit")
    elif _git(root, "status", "--porcelain"):
        raise GitCommandError(
            "Hay cambios locales sin guardar en un commit. Prepáralos y crea el commit antes de publicar.")

    visibility = "--private" if private else "--public"
    return _gh(
        root, "repo", "create", name, "--source", root, "--remote", "origin",
        visibility, "--push")


def _parse_status(output):
    """Convierte `git status --porcelain` en elementos para la lista del panel."""
    items = []
    for line in output.splitlines():
        if line.startswith("## ") or len(line) < 4:
            continue
        index_status, worktree_status = line[:2]
        path = line[3:]
        if " -> " in path:
            path = path.rsplit(" -> ", 1)[-1]
        if ("U" in (index_status + worktree_status)
                or (index_status, worktree_status) in {("A", "A"), ("D", "D")}):
            description = "Conflicto"
        elif index_status == "?":
            description = "Sin seguimiento"
        elif index_status != " " and worktree_status != " ":
            description = "Preparado y modificado"
        elif index_status != " ":
            description = "Preparado"
        else:
            description = "Modificado"
        items.append((description, path))
    return items


def _github_url(remote):
    """Devuelve una URL web solo para remotos alojados en github.com."""
    from urllib.parse import urlparse

    if remote.startswith("git@github.com:"):
        path = remote[len("git@github.com:"):]
    elif remote.startswith("ssh://git@github.com/"):
        path = remote[len("ssh://git@github.com/"):]
    else:
        parsed = urlparse(remote)
        if parsed.scheme not in {"https", "http"} or parsed.hostname != "github.com":
            return None
        path = parsed.path.lstrip("/")
    path = path.removesuffix(".git").strip("/")
    return f"https://github.com/{path}" if path else None


def _load_snapshot(repo):
    try:
        root = _git(repo, "rev-parse", "--show-toplevel")
    except GitCommandError as exc:
        if "No se encontró Git." in str(exc):
            raise
        return {
            "is_repo": False,
            "root": os.path.abspath(repo),
            "branch": "Sin inicializar",
            "remote": "",
            "branches": [],
            "items": [],
            "history": [],
        }
    status = _git(root, "status", "--porcelain=v1", "--branch", "--untracked-files=all")
    try:
        remote = _git(root, "remote", "get-url", "origin")
    except GitCommandError:
        remote = ""
    branch = _git(root, "branch", "--show-current") or "(HEAD separado)"
    branches = _git(root, "branch", "--format=%(refname:short)").splitlines()
    try:
        history = _git(root, "log", "-5", "--pretty=format:%h%x09%s")
    except GitCommandError:
        history = ""
    return {
        "is_repo": True,
        "root": root,
        "branch": branch,
        "remote": remote,
        "branches": branches,
        "items": _parse_status(status),
        "history": history.splitlines(),
    }


def _open_panel():
    global _dialog
    import tkinter as tk
    from tkinter import messagebox, ttk

    app = _api._app
    repo = _api.get_project_path()
    if not repo:
        messagebox.showinfo(
            "GitHub", "Abre una carpeta de proyecto antes de gestionar GitHub.",
            parent=app.root)
        return
    if _dialog is not None:
        try:
            if _dialog.winfo_exists():
                _dialog.lift()
                _dialog.focus_set()
                return
        except tk.TclError:
            pass

    dialog = tk.Toplevel(app.root)
    _dialog = dialog
    dialog.title("GitHub · Gestión del repositorio")
    dialog.transient(app.root)
    dialog.geometry("760x590")
    dialog.minsize(620, 480)

    frame = ttk.Frame(dialog, padding=12)
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text="Repositorio", font=("TkDefaultFont", 10, "bold")).pack(anchor="w")
    repo_var = tk.StringVar(value=repo)
    ttk.Label(frame, textvariable=repo_var).pack(anchor="w", pady=(2, 8))

    details = ttk.Frame(frame)
    details.pack(fill="x", pady=(0, 8))
    branch_var = tk.StringVar(value="Cargando…")
    remote_var = tk.StringVar(value="Remoto: comprobando…")
    ttk.Label(details, text="Rama:").pack(side="left")
    branch_box = ttk.Combobox(details, textvariable=branch_var, state="readonly", width=26)
    branch_box.pack(side="left", padx=(5, 16))
    ttk.Label(details, textvariable=remote_var).pack(side="left", fill="x", expand=True)

    ttk.Label(frame, text="Cambios locales").pack(anchor="w")
    status_list = tk.Listbox(frame, height=10, activestyle="dotbox")
    status_list.pack(fill="both", expand=True, pady=(4, 8))

    action_row = ttk.Frame(frame)
    action_row.pack(fill="x", pady=(0, 8))
    publish_row = ttk.Frame(frame)
    publish_row.pack(fill="x", pady=(0, 8))
    output = tk.Text(frame, height=7, wrap="word", state="disabled")
    output.pack(fill="both", expand=True)
    status_var = tk.StringVar(value="Listo")
    ttk.Label(frame, textvariable=status_var, anchor="w").pack(fill="x", pady=(6, 0))

    controls = []
    busy = {"value": False}
    events = queue.Queue()
    poll_id = {"value": None}
    current = {"snapshot": None}
    current_history = {"lines": None}
    theme_binding_id = None

    def apply_theme(_event=None):
        palette = app._palette()
        dialog.configure(background=palette["bg"])
        for widget in (status_list, output):
            widget.configure(
                background=palette["surface"], foreground=palette["fg"],
                selectbackground=palette["selection"],
                selectforeground=palette["selection_fg"],
                highlightbackground=palette["border"],
                highlightcolor=palette["border"])
        output.configure(insertbackground=palette["fg"])

    def show_output(text):
        output.configure(state="normal")
        output.insert("end", (text or "Operación completada.") + "\n")
        output.see("end")
        output.configure(state="disabled")

    def apply_snapshot(snapshot):
        current["snapshot"] = snapshot
        repo_var.set(snapshot["root"])
        branch_var.set(snapshot["branch"])
        branch_box.configure(values=snapshot["branches"])
        remote_var.set("Remoto: " + (snapshot["remote"] or "sin configurar"))
        status_list.delete(0, "end")
        if not snapshot["is_repo"]:
            status_list.insert("end", "Esta carpeta aún no es un repositorio Git.")
            status_var.set("Publica el proyecto para inicializar Git y crear el repositorio en GitHub.")
            for control in controls:
                control.configure(state="disabled")
            refresh_button.configure(state="normal")
            publish_button.configure(state="normal")
            clone_button.configure(state="normal")
            return
        if snapshot["items"]:
            for label, path in snapshot["items"]:
                status_list.insert("end", f"{label:<24} {path}")
        else:
            status_list.insert("end", "Sin cambios locales")
        if snapshot["history"] != current_history["lines"]:
            for line in snapshot["history"]:
                show_output("Último commit: " + line)
            current_history["lines"] = snapshot["history"]
        for control in controls:
            control.configure(state="normal")
        publish_button.configure(state="disabled" if snapshot["remote"] else "normal")
        if not snapshot["remote"]:
            push_button.configure(state="disabled")
            pull_button.configure(state="disabled")
            fetch_button.configure(state="disabled")
            open_button.configure(state="disabled")

    def poll():
        if not dialog.winfo_exists():
            return
        try:
            kind, label, value = events.get_nowait()
        except queue.Empty:
            poll_id["value"] = dialog.after(100, poll)
            return
        busy["value"] = False
        for control in controls:
            control.configure(state="normal")
        if kind == "snapshot":
            apply_snapshot(value)
            status_var.set("Actualizado" if value["is_repo"] else "Listo para publicar")
        elif kind == "error":
            status_var.set("Error en: " + label)
            show_output(f"{label}: {value}")
            if label == "Actualizar":
                status_list.delete(0, "end")
                status_list.insert("end", "No se pudo leer el repositorio.")
                for control in controls:
                    control.configure(state="disabled")
                refresh_button.configure(state="normal")
            else:
                refresh()
        else:
            show_output(value)
            status_var.set(label + " completado")
            refresh()
        poll_id["value"] = dialog.after(100, poll)

    def launch(label, operation, *, snapshot=False):
        if busy["value"] or not dialog.winfo_exists():
            return
        busy["value"] = True
        status_var.set(label + "…")
        for control in controls:
            control.configure(state="disabled")

        def worker():
            try:
                result = operation()
                events.put(("snapshot" if snapshot else "result", label, result))
            except Exception as exc:
                events.put(("error", label, str(exc)))

        threading.Thread(target=worker, daemon=True).start()
        if poll_id["value"] is None:
            poll_id["value"] = dialog.after(100, poll)

    def refresh():
        launch("Actualizar", lambda: _load_snapshot(repo), snapshot=True)

    def stage_all():
        launch("Preparar todos los cambios", lambda: _git(
            current["snapshot"]["root"], "add", "--all"))

    def commit():
        message = commit_var.get().strip()
        if not message:
            messagebox.showwarning("Commit", "Escribe un mensaje para el commit.", parent=dialog)
            return
        if not messagebox.askyesno(
                "Crear commit", f"¿Crear un commit con los cambios preparados?\n\n{message}",
                parent=dialog):
            return
        root = current["snapshot"]["root"]
        launch("Crear commit", lambda: _git(root, "commit", "-m", message))

    def fetch():
        root = current["snapshot"]["root"]
        if messagebox.askyesno("Fetch", "¿Consultar cambios remotos de origin?", parent=dialog):
            launch("Fetch", lambda: _git(root, "fetch", "--prune", "origin"))

    def pull():
        root = current["snapshot"]["root"]
        if messagebox.askyesno(
                "Pull", "¿Integrar los cambios remotos mediante avance rápido?",
                parent=dialog):
            launch("Pull", lambda: _git(root, "pull", "--ff-only"))

    def push():
        snapshot = current["snapshot"]
        if snapshot["branch"] == "(HEAD separado)":
            messagebox.showwarning("Push", "Cambia a una rama antes de publicar.", parent=dialog)
            return
        if messagebox.askyesno(
                "Push", f"Publicar la rama «{snapshot['branch']}» en origin?",
                parent=dialog):
            launch("Push", lambda: _git(
                snapshot["root"], "push", "--set-upstream", "origin", "HEAD"))

    def checkout():
        snapshot = current["snapshot"]
        target = branch_var.get()
        if not target or target == snapshot["branch"]:
            return
        if snapshot["items"]:
            messagebox.showwarning(
                "Cambiar rama", "Guarda o prepara los cambios antes de cambiar de rama.",
                parent=dialog)
            return
        if not messagebox.askyesno("Cambiar rama", f"¿Cambiar a «{target}»?", parent=dialog):
            branch_var.set(snapshot["branch"])
            return
        launch("Cambiar rama", lambda: _git(snapshot["root"], "switch", "--", target))

    def open_remote():
        import webbrowser

        snapshot = current["snapshot"]
        url = _github_url(snapshot["remote"])
        if not url:
            messagebox.showwarning("GitHub", "El remoto origin no es una URL de github.com.", parent=dialog)
            return
        webbrowser.open(url)

    def clone_from_panel():
        _clone_dialog(dialog)

    def publish():
        from tkinter import simpledialog

        default_name = re.sub(
            r"[^A-Za-z0-9._-]+", "-", os.path.basename(os.path.normpath(repo))).strip("-.")
        default_name = default_name or "mi-proyecto"
        name = simpledialog.askstring(
            "Publicar proyecto", "Nombre del repositorio (o usuario/repositorio):",
            initialvalue=default_name, parent=dialog)
        if not name or not name.strip():
            return
        private = messagebox.askyesnocancel(
            "Visibilidad del repositorio",
            "¿Crear el repositorio como privado?\n\nSí: privado · No: público",
            parent=dialog)
        if private is None:
            return
        visibility = "privado" if private else "público"
        if not messagebox.askyesno(
                "Confirmar publicación",
                f"Se subirá el contenido no ignorado y el historial de commits "
                f"a un repositorio {visibility} llamado «{name.strip()}».\n\n"
                "Comprueba antes que no haya claves, tokens ni datos privados.\n\n"
                "¿Continuar?",
                parent=dialog):
            return
        launch("Publicar proyecto", lambda: _publish_project(repo, name.strip(), private))

    refresh_button = ttk.Button(action_row, text="Actualizar", command=refresh)
    refresh_button.pack(side="left")
    ttk.Button(action_row, text="Preparar todos", command=stage_all).pack(side="left", padx=(5, 0))
    commit_var = tk.StringVar()
    ttk.Entry(action_row, textvariable=commit_var).pack(side="left", fill="x", expand=True, padx=(8, 4))
    ttk.Button(action_row, text="Commit", command=commit).pack(side="left")
    fetch_button = ttk.Button(action_row, text="Fetch", command=fetch)
    fetch_button.pack(side="left", padx=(5, 0))
    pull_button = ttk.Button(action_row, text="Pull", command=pull)
    pull_button.pack(side="left", padx=(5, 0))
    push_button = ttk.Button(action_row, text="Push", command=push)
    push_button.pack(side="left", padx=(5, 0))
    open_button = ttk.Button(action_row, text="Abrir GitHub", command=open_remote)
    open_button.pack(side="left", padx=(5, 0))
    publish_button = ttk.Button(
        publish_row, text="Publicar proyecto en GitHub…", command=publish)
    publish_button.pack(side="left")
    clone_button = ttk.Button(
        publish_row, text="Clonar repositorio…", command=clone_from_panel)
    clone_button.pack(side="left", padx=(6, 0))
    controls.extend(action_row.winfo_children())
    controls.append(branch_box)
    controls.append(publish_button)
    controls.append(clone_button)
    branch_box.bind("<<ComboboxSelected>>", lambda _event: checkout())

    def close():
        global _dialog, _close_dialog
        if theme_binding_id is not None:
            try:
                app.root.unbind("<<TurboPyThemeChanged>>", theme_binding_id)
            except tk.TclError:
                pass
        if poll_id["value"] is not None:
            try:
                dialog.after_cancel(poll_id["value"])
            except tk.TclError:
                pass
        _dialog = None
        _close_dialog = None
        dialog.destroy()

    _close_dialog = close
    dialog.protocol("WM_DELETE_WINDOW", close)
    theme_binding_id = app.root.bind(
        "<<TurboPyThemeChanged>>", apply_theme, add="+")
    apply_theme()
    app._center_popup(dialog)
    refresh()


def _clone_dialog(parent=None):
    global _clone_active
    import tkinter as tk
    from tkinter import filedialog, messagebox, simpledialog

    app = _api._app
    if _clone_active:
        messagebox.showinfo("Clonar repositorio", "Ya hay una clonación en curso.",
                            parent=parent or app.root)
        return

    remote = simpledialog.askstring(
        "Clonar repositorio", "URL HTTPS o SSH de GitHub:", parent=parent or app.root)
    if not remote or not remote.strip():
        return
    remote = remote.strip()
    try:
        name = _repository_name_from_url(remote)
    except GitCommandError as exc:
        messagebox.showerror("Clonar repositorio", str(exc), parent=parent or app.root)
        return

    initialdir = _api.get_project_path() or os.path.expanduser("~")
    destination_parent = filedialog.askdirectory(
        title=f"Carpeta donde crear {name}", initialdir=initialdir,
        parent=parent or app.root)
    if not destination_parent:
        return
    destination = os.path.join(destination_parent, name)
    if os.path.exists(destination):
        messagebox.showerror(
            "Clonar repositorio",
            f"Ya existe la carpeta de destino:\n{destination}\n\nElige otra ubicación.",
            parent=parent or app.root)
        return
    if not messagebox.askyesno(
            "Confirmar clonación",
            f"Se descargará el repositorio en:\n{destination}\n\n¿Continuar?",
            parent=parent or app.root):
        return

    _clone_active = True
    app.set_status(f"Clonando {name}…")

    def completed(path, error):
        global _clone_active, _close_dialog
        _clone_active = False
        if error is not None:
            messagebox.showerror("Clonar repositorio", str(error), parent=app.root)
            app.set_status("No se pudo clonar el repositorio")
            return
        if _close_dialog is not None:
            _close_dialog()
        app.open_project(path)
        app.set_status(f"Repositorio clonado: {path}")

    app._run_async(lambda: _clone_repository(remote, destination_parent), completed)


def init(api):
    global _api
    _api = api
    api.register_menu_item("GitHub · Gestionar repositorio…", _open_panel)
    api.register_menu_item("GitHub · Clonar repositorio…", _clone_dialog)
    api.log("plugin «github» cargado")


def shutdown(api):
    global _dialog, _close_dialog
    if _close_dialog is not None:
        try:
            _close_dialog()
        except Exception:
            pass
    _dialog = None
    _close_dialog = None
    api.log("plugin «github» descargado")
