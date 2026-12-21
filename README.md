# turbopy

Editor de desarrollo para Python con analizador de código y sistema de plugins.
Interfaz gráfica construida con `tkinter` (sin dependencias externas).

![turbopy](docs/screenshot.png)

## Requisitos

- Python 3.10 o superior (probado con 3.14).
- `tkinter` (incluido en la instalación estándar de Python en Windows/macOS;
  en Linux: `sudo apt install python3-tk`).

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

El mismo análisis está disponible sin GUI con `--analyze` (ver arriba).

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
| `get_cursor()` / `current_file()` | posición y fichero activo |
| `analyze_current_file()` / `analyze_project()` | resultados del analizador |
| `get_project_path()` | carpeta del proyecto abierta |
| `log(m)` / `status(m)` / `messagebox(t, m)` | registro, estado, diálogo |

Plugins de ejemplo incluidos:

- `plugins/herramientas.py`: plantillas de función, generador de docstrings y
  resumen del fichero actual.
- `plugins/estadisticas.py`: estadísticas del proyecto (ficheros, funciones,
  librerías más usadas, funciones más complejas).

## Estructura

```
turbopy/
├── turbopy.py              # aplicación principal (GUI + modo CLI --analyze)
├── core/
│   ├── analyzer.py         # análisis estático AST (ficheros, clases, funciones)
│   └── plugin_manager.py   # carga de plugins + TurboPyAPI
└── plugins/
    ├── herramientas.py     # plugin de ejemplo
    └── estadisticas.py     # plugin de ejemplo
```