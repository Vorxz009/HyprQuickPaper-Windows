# HyprQuickPaper

HyprQuickPaper es un port nativo para Windows basado en HyprQuickPaper para GNOME. Reúne tus fondos de pantalla en un selector visual: permite recorrer y filtrar las imágenes de una carpeta, ver fondos instalados de Wallpaper Engine y buscar opciones en línea desde la misma interfaz.

![Vista de HyprQuickPaper](assets/hyprquickpaper.png)

## Repositorio original

[**Visitar HyprQuickPaper para GNOME ↗**](https://github.com/hugo-sants/hyprquickpaper-gnome)

Esta versión intenta conservar lo más posible la idea y la apariencia del proyecto original, con modificaciones para adaptarlo a Windows. Todavía hay algunas diferencias y fallos visuales.

La aplicación está escrita principalmente en Python y usa Tkinter para la interfaz, junto con Pillow y NumPy para trabajar con imágenes. Se integra con Windows mediante sus API nativas para aplicar fondos y detectar atajos globales con hooks de teclado de bajo nivel. El proyecto usa la biblioteca estándar de Python y no depende de GTK, Bash, jq ni ImageMagick.

## Qué puedes hacer

- Explorar los fondos de una carpeta local en un carrusel. La imagen seleccionada se muestra destacada y se previsualiza en el escritorio.
- Filtrar la colección por nombre y por color predominante. La aplicación crea miniaturas y guarda datos de color para que esos filtros estén disponibles al volver a abrirla.
- Ajustar la apariencia del selector: cantidad de imágenes visibles, separación, perspectiva, escala, color del borde y transparencia.
- Elegir cómo se ajusta la imagen al escritorio, con opciones como rellenar, encajar, estirar, centrar o mosaico.
- Buscar fondos en Wallhaven con ayuda de Codex o Claude. El asistente convierte una descripción en parámetros de búsqueda; para usar esta función necesitas tener instalado el programa de línea de comandos correspondiente y haber iniciado sesión.
- Consultar resultados de Steam Workshop para Wallpaper Engine y buscar fondos animados en Moewalls. La aplicación usa Wallpaper Engine para gestionar los fondos animados compatibles.
- Configurar atajos globales para abrir y cerrar el selector. Los valores iniciales son `Win+W` y `Win+Q`.

Las búsquedas en línea son opcionales y sus fuentes se pueden activar o desactivar en los ajustes. La colección local sigue disponible aunque no uses esas búsquedas.

## Capturas de la interfaz

| Sección | Descripción | Captura |
| --- | --- | --- |
| Filtro por color | Permite mostrar fondos según su color predominante. | <img src="assets/Colors.jpg" alt="Selector con filtros por color" width="480"> |
| Búsqueda | Barra para buscar fondos en las fuentes disponibles. | <img src="assets/Search.jpg" alt="Barra de búsqueda de fondos" width="480"> |
| Ajustes | Opciones para personalizar el carrusel y su apariencia. | <img src="assets/Settings.jpg" alt="Panel de ajustes de HyprQuickPaper" width="480"> |
| Selector de fondos | Carrusel para recorrer y previsualizar los fondos. | <img src="assets/Wallpaper.jpg" alt="Carrusel de fondos de pantalla" width="480"> |

## Requisitos

Para instalar la versión descargable solo necesitas Windows. El paquete incluye el ejecutable y sus dependencias, así que no hace falta instalar Python.

Las funciones siguientes son opcionales:

- Las búsquedas en línea necesitan conexión a Internet. Las búsquedas asistidas también necesitan Codex CLI o Claude CLI, instalado y con una sesión iniciada.
- Para consultar o aplicar fondos de Wallpaper Engine necesitas tenerlo instalado. Algunas funciones de Steam también necesitan que Steam esté disponible.

## Descargar e instalar

Descarga `HyprQuickPaper-Windows-x64.zip` desde [Releases](https://github.com/Vorxz009/HyprQuickPaper-Windows/releases/latest), extrae todos sus archivos y ejecuta `Install-HyprQuickPaper.bat`. El instalador copia la aplicación a tu perfil de Windows y crea un acceso en el menú Inicio. No requiere permisos de administrador.

La primera versión no incluye una firma digital de editor, por lo que Windows puede mostrar un aviso al abrirla.

## Ejecutar desde el código fuente

Para trabajar con el código fuente, necesitas Python 3.10 o posterior, `pip`, Pillow y NumPy. Instala las dependencias:

```powershell
python -m pip install -r requirements.txt
```

Abre una terminal en la carpeta del proyecto y ejecuta:

```powershell
python app.py
```

También puedes usar `pythonw app.py` para abrir la aplicación sin dejar una ventana de terminal visible.

El instalador para desarrolladores `scripts/install.bat` compila el componente nativo de búsqueda; para ello requiere CMake y las herramientas de C++ de Visual Studio 2022. Si ese componente no está disponible, la aplicación usa una barra de búsqueda de Tkinter.

La primera vez, abre los ajustes y elige la carpeta donde guardas tus fondos. HyprQuickPaper reconoce imágenes JPG, JPEG, PNG, BMP y WebP. Desde los ajustes también puedes seleccionar las fuentes de búsqueda, cambiar la apariencia y modificar los atajos. Al guardar cambios en los atajos, la aplicación actualiza el servicio que los atiende.

Al recorrer el carrusel, HyprQuickPaper previsualiza en el escritorio el fondo seleccionado. Al activarlo, el selector se cierra y ese fondo queda aplicado. Si una fuente en línea no está disponible, puedes seguir usando tu colección local y las demás fuentes que tengas activadas.

## Organización del proyecto

| Archivo o carpeta | Función |
| --- | --- |
| `app.py` | Interfaz principal, selector, ajustes y coordinación de búsquedas. |
| `cache/` | Creación de miniaturas y metadatos de color para las imágenes locales. |
| `other/` | Integraciones de búsqueda, Wallpaper Engine, Windows y servicios en línea. |
| `ui/` | Componentes de interfaz, incluida la barra de búsqueda nativa. |
| `wallpaper/` | Cálculos y clasificación de colores. |
| `native/` | Componente de búsqueda en C++ para Windows y sus recursos gráficos. |
| `scripts/` | Instaladores para Windows. |
| `packaging/` | Archivos para construir el paquete descargable y su instalador. |
| `.github/workflows/` | Flujo que compila y publica una versión descargable. |
| `hooks/` | Scripts auxiliares para conectar eventos de herramientas compatibles. |
| `assets/` | Recursos gráficos de la aplicación. |
| `config/` | Valores de configuración de la aplicación. |
| `requirements.txt` | Dependencias de Python. |

## Si algo no funciona

- **No aparecen fondos:** revisa que la carpeta elegida exista y contenga imágenes en uno de los formatos admitidos.
- **Falla una búsqueda asistida:** confirma que el CLI elegido esté instalado y que la sesión siga activa. También puedes desactivar esa fuente en los ajustes.
- **No se compila la barra de búsqueda:** comprueba que estén instalados CMake y el componente de desarrollo de C++ de Visual Studio 2022, y vuelve a ejecutar el instalador.
- **No se aplica un fondo animado:** comprueba que Wallpaper Engine esté instalado y disponible.

