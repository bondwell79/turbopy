# turbopy

Editor de desarrollo para Python con analizador de código y sistema de plugins.
Interfaz gráfica construida con `tkinter` (sin dependencias externas).

![turbopy](docs/screenshot.png)

## Requisitos

- En Windows, la carpeta distribuida incluye CPython 3.15.3 y `tkinter`; inicia
  el editor con `Turbopy.bat`. No requiere una instalacion previa de Python.
- Para ejecutar `python turbopy.py` desde una consola se puede usar Python 3.10
  o superior con `tkinter`.

## Uso

```bash
# Abrir la GUI (con o sin carpeta de proyecto)
python turbopy.py
python turbopy.py mi_proyecto/

# Analizador en modo línea de comandos (sin GUI)
python turbopy.py --analyze mi_proyecto/            # informe por pantalla
python turbopy.py --analyze mi_proyecto/ -o informe.txt
python turbopy.py --analyze mi_proyecto/ --json -o informe.json
```

## Características

### 1. Editor avanzado (estilo VSCode)

- Pestañas de ficheros con indicador de cambios sin guardar (●).
- Números de línea, resaltado de sintaxis Python, indentación automática.
- Abrir/guardar/guardar como, crear ficheros, cerrar pestañas.
- Buscar (Ctrl+F), buscar y reemplazar (Ctrl+H), buscar en todo el proyecto
  (Ctrl+Shift+F), ir a línea (Ctrl+G).
- Atajos: Ctrl+N (nuevo), Ctrl+O (abrir), Ctrl+S (guardar), Ctrl+W (cerrar),
  Ctrl+B (re-analizar), Ctrl+Z/Y (deshacer/rehacer), Ctrl+X/C/V.
- Zoom con Ctrl+rueda o Ctrl+/Ctrl- (Ctrl+0 restablece).
- Barra de estado con posición del cursor (Ln/Col) y mensajes.

### 2. Analizador de funciones y librerías

Al abrir una carpeta (`Archivo ▸ Abrir carpeta…`), el panel lateral derecho
construye un árbol con:

- **Librerías** importadas por el proyecto (con nº de usos y si son estándar).
- **Ficheros** del proyecto (ignora `.git`, `__pycache__`, `venv`, etc.).
- **Clases**, **funciones/métodos** y **bloques** `if __name__ == "__main__"`.

Al seleccionar una función se muestra su detalle: fichero y rango de líneas,
firma completa, docstring, complejidad estimada, sentencias, categorías
(E/S, HTTP, ficheros, matemáticas…), llamadas externas y una **descripción en
español de lo que hace**. Los informes se pueden exportar a texto o JSON
(`Proyecto ▸ Exportar informe de análisis…`).

Con el menú contextual de una función se dibujan automáticamente hasta cinco
niveles de conexiones hacia las funciones que la llaman y las que llama. Las
conexiones muestran si cada llamada aparece en una condición o dentro de un bucle.

El mismo análisis está disponible sin GUI con `--analyze` (ver arriba).

Desde `Proyecto ▸ Ejecutar proyecto`, TurboPy ejecuta el fichero Python activo
dentro de la carpeta del proyecto. Si no hay uno activo, busca `main.py`,
`app.py` o `__main__.py` y, si no los encuentra, permite seleccionar el fichero.
TurboPy ejecuta ese programa con el intérprete incluido en `python/python.exe`.
Los paquetes de `Proyecto ▸ Paquetes Python…` se guardan en `librerias/` y
quedan disponibles para los proyectos que se abran desde esta instalación de
TurboPy.

`turbopy.py` calcula las rutas absolutas de `python/` y `librerias/` a partir de
su propio directorio. Por eso se puede comprimir la carpeta completa, extraerla
en otra ubicación y seguir usando el runtime incluido sin editar rutas ni
depender de otras instalaciones de Python. Si falta `python/python.exe`, TurboPy
descarga la última versión estable de CPython desde python.org en esa misma
carpeta.

### 3. Plugins en Python

Los plugins son módulos `.py` situados en:

- `turbopy/plugins/` (incluidos con la aplicación), o
- `~/.turbopy/plugins/` (de usuario).

Se cargan automáticamente al arrancar; también se pueden cargar en caliente con
`Plugins ▸ Cargar plugin desde fichero…` y recargar con `Plugins ▸ Recargar
plugins…`.

Un plugin mínimo:

```python
def init(api):
    api.register_menu_item("Mi acción", mi_callback)

def mi_callback():
    api.status("¡Hola desde un plugin!")
```

API disponible en `init(api)`:

| Método | Descripción |
|---|---|
| `register_menu_item(label, cb)` | añade entrada al menú Plugins |
| `register_command(name, cb)` | registra un comando |
| `get_editor()` / `open_text()` | widget del editor / contenido del fichero |
| `insert_text(t)` / `replace_selection(t)` | edición en el cursor |
| `add_editor_bottom_panel(widget, weight)` / `remove_editor_bottom_panel(widget)` | panel inferior redimensionable del editor |
| `get_cursor()` / `current_file()` | posición y fichero activo |
| `analyze_current_file()` / `analyze_project()` | resultados del analizador |
| `get_project_path()` | carpeta del proyecto abierta |
| `log(m)` / `status(m)` / `messagebox(t, m)` | registro, estado, diálogo |

Plugins de ejemplo incluidos:

- `plugins/herramientas.py`: plantillas de función, generador de docstrings y
  resumen del fichero actual.
- `plugins/estadisticas.py`: estadísticas del proyecto (ficheros, funciones,
  librerías más usadas, funciones más complejas).
- `plugins/llms.py`: chat agéntico con lectura, escritura, listado y búsqueda
  de ficheros acotados al proyecto, ejecución Python con confirmación y
  comprobación con `py_compile`; permite limitar escritura a la selección,
  ficheros abiertos o todo el proyecto.
  También ofrece autocompletado con `Ctrl+Espacio` y análisis de código. En
  «Plugins» se configura un endpoint compatible con OpenAI Chat Completions;
  por defecto usa Ollama en `localhost`. El autocompletado automático es
  opcional y solicita una sugerencia tras 700 ms sin escribir. Los ajustes,
  incluido el timeout de respuesta (1–600 segundos), el límite de llamadas a
  herramientas (1–256), el contexto máximo estimado (1024–262144 tokens), el
  prompt de sistema y la clave API, se guardan en `~/.turbopy/llms.json`. Al
  superar el 80 % del contexto, el agente purga primero los turnos antiguos y
  conserva los prompts de sistema y las definiciones de herramientas.
- `plugins/findwrongs.py`: comprueba la sintaxis mientras se escribe y marca
  en rojo la línea con errores de sintaxis o compilación.
- `plugins/github.py`: panel emergente para revisar cambios y ramas del
  repositorio, preparar archivos, crear commits y sincronizar con `origin`
  usando Git instalado en el sistema. También inicializa y publica proyectos
  nuevos con GitHub CLI (`gh`); requiere ejecutar `gh auth login` previamente.
- `plugins/codigo_muerto.py`: detecta posibles funciones, clases, librerías
  importadas y variables sin referencias; las resalta en el árbol del proyecto
  y permite saltar a la línea del hallazgo.

#### Gestión de repositorios GitHub

El plugin `plugins/github.py` abre un panel desde `Plugins ▸ GitHub · Gestionar
repositorio…`. Requiere **Git** instalado y disponible en `PATH`. Para crear un
repositorio nuevo en GitHub también requiere **GitHub CLI** (`gh`) y una cuenta
con sesión iniciada. El panel sigue el modo claro/oscuro de TurboPy y se adapta
si se cambia el tema con la ventana abierta. En Windows se puede instalar con:

```powershell
winget install --id GitHub.cli
```

Después, abre una terminal y autentícate una vez:

```powershell
gh auth login
```

En TurboPy, abre primero la carpeta del proyecto y luego el panel GitHub:

- **Clonar:** elige `Plugins ▸ GitHub · Clonar repositorio…` (también aparece
  como botón en el panel), pega una URL HTTPS o SSH de GitHub y selecciona la
  carpeta donde guardar el proyecto. TurboPy crea dentro una carpeta con el
  nombre del repositorio y la abre al terminar. La carpeta de destino no debe
  existir. Clonar repositorios públicos solo requiere Git; para repositorios
  privados configura antes el acceso de Git mediante SSH o el administrador de
  credenciales del sistema. No hace falta GitHub CLI para clonar.
- **Proyecto nuevo o sin remoto:** pulsa `Publicar proyecto en GitHub…`, indica
  el nombre (o `usuario/repositorio`) y elige si será privado o público. Tras
  confirmar, TurboPy inicializa Git si hace falta, prepara los archivos no
  ignorados, crea el commit inicial cuando no hay commits y crea el repositorio
  remoto `origin` para subirlo.
- **Repositorio Git existente sin remoto `origin`:** puedes publicarlo con el
  mismo botón si el directorio de trabajo está limpio. Si hay cambios sin
  commit, prepáralos y crea el commit antes de publicar.
- **Repositorio con `origin`:** usa `Push` para publicar la rama actual. Usa
  `Fetch` para consultar cambios remotos y `Pull` para integrar cambios solo
  cuando Git pueda hacerlo mediante avance rápido; los conflictos no se
  fusionan automáticamente.
- **Ramas:** selecciona una rama en el panel para cambiar a ella. El cambio se
  bloquea mientras haya cambios locales sin guardar.

Antes de confirmar una publicación, revisa que los archivos que Git incluirá
no contengan claves, tokens, contraseñas ni datos privados. Añade esos archivos
a `.gitignore` si no deben subirse. TurboPy no almacena credenciales: la sesión
de GitHub CLI gestiona la creación de repositorios nuevos y Git usa la
configuración de credenciales o SSH del sistema para las operaciones remotas.
Si aparece el error de que no se encuentra `gh`, instala GitHub CLI, ejecuta
`gh auth login` y vuelve a abrir o actualizar el panel.

## Estructura

```
turbopy/
├── Turbopy.bat            # inicia el editor con el Python incluido
├── turbopy.py              # aplicación principal (GUI + modo CLI --analyze)
├── python/                 # runtime CPython 3.15.3 de esta instalación
├── librerias/              # paquetes locales instalados desde TurboPy
├── core/
│   ├── analyzer.py         # análisis estático AST (ficheros, clases, funciones)
│   ├── plugin_manager.py   # carga de plugins + TurboPyAPI
│   └── python_runtime.py   # descarga/gestión del Python local
└── plugins/
    ├── herramientas.py     # plugin de ejemplo
    ├── estadisticas.py     # plugin de ejemplo
    ├── llms.py             # autocompletado a petición mediante un LLM
    └── findwrongs.py       # diagnóstico de sintaxis en el editor
```

## Autor

Programado por Rubén Pastor.
