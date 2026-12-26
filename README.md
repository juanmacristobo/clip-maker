# Clip Maker

Convierte vlogs largos en shorts verticales con subtítulos, desde tu PC y sin pagar nada.
Vos pasás el vlog, la app propone momentos y solo genera los que aprobás. No publica nada.

## Cómo se usa

1. Doble clic en `iniciar.bat`. Se abre `http://127.0.0.1:8010`. Dejá la ventana negra abierta.
2. Pegá uno o varios links de YouTube, uno por línea, o elegí un archivo de tu carpeta. Los vlogs se procesan de a
   uno: podés dejar la lista a la noche y aprobar los momentos a la mañana.
3. Mirá cada momento propuesto. Podés elegir entre tres títulos, corregir los subtítulos, la descripción y los
   hashtags, o descartarlo. Con **Recortar en vertical** arrastrás el comienzo y el final viendo cómo queda.
4. Tocá **Aprobar y generar**. El short queda en tu carpeta `editados`, y Clip Uploader lo detecta solo.

Cada short dura hasta 40 segundos y sale en 1080x1920. Nunca se modifica el vlog original.

Si cambiás un short ya generado, tocá **Actualizar el video**: el nuevo reemplaza al anterior, y el viejo se borra recién
cuando el nuevo salió bien. Los demás archivos de la carpeta no se tocan.

Al lado de cada short queda un archivo `.json` con el mismo nombre, que tiene el título, la descripción y los
hashtags para publicarlo.

## Qué hace con el video

- **Encuadre:** si hay una persona, la sigue en pantalla completa. Si hay varias separadas, muestra a todas
  sobre un fondo desenfocado. Si no hay caras, usa un cuadro más ancho para no perder lo que se ve.
- **Subtítulos:** en español, con la palabra que se está diciendo resaltada. Van en minúscula y sin puntuación,
  salvo el signo «?». Los colores, la tipografía, el tamaño y
  la posición se eligen en la pantalla de inicio.
- **Tarjeta final** de 2 segundos con el texto que quieras, como «vlog completo en mi canal». Podés sumarle
  tu foto de perfil, que queda guardada solo en tu PC. Si el short ya llega a 40 segundos, va sobre el final. Se apaga en general o por short.
- **Título** chico al inicio, **zooms** en comienzos de frase y **cortes de silencio**. Se apagan por short.
- **Palabras censuradas:** corta un pedacito del audio de las palabras que pueden traer problemas en TikTok y
  las tapa a medias en los subtítulos y el título (`p*to`). Se entienden, pero no se escuchan enteras. TikTok no publica una lista oficial: la inicial es orientativa y se edita en la
  pantalla de inicio. Se apaga por short.
- **Volumen** parejo, al nivel que usan las redes. No agrega música.

La transcripción vuelve a escuchar sola las partes largas que quedaron sin texto. En los vlogs que procesaste antes de
esta mejora, tocá **Volver a escucharlas**: suma las frases que falten sin cambiar las que ya están.

## Aprende de tu gusto

Los momentos que aprobás y descartás se guardan en `data/gusto.json`, y los últimos van como ejemplo cuando la IA
puntúa los de un vlog nuevo. Podés borrar lo aprendido desde la pantalla de inicio.

## Quién elige los momentos

La app usa la primera opción que esté disponible. En **Buscar momentos de nuevo** podés elegir otra.

| Opción | Qué necesita |
|---|---|
| Claude | Claude Code instalado y tu suscripción activa |
| IA de tu PC | [Ollama](https://ollama.com/download) y un modelo: `ollama pull qwen3:8b` (unos 5 GB). Tarda unos 2 minutos por cada 8 de vlog con una GTX 1660, más unos 6 segundos por momento para los textos |
| Básico | Nada. Usa reglas simples, así que elige peor |
| Copiar y pegar | Cualquier chat de IA: copiás el pedido y pegás la respuesta |

La transcripción, el encuadre y los subtítulos corren siempre en tu PC, sin suscripción.

## Instalación

Necesita Windows, [uv](https://docs.astral.sh/uv/), FFmpeg y Node.js (para los links de YouTube).
La primera vez baja las librerías y el modelo de voz, que ocupan unos 4 GB. Con placa NVIDIA va mucho más rápido.

Para cambiar carpetas u otras opciones, copiá `.env.example` como `.env`.

## Si algo falla

- **Un link de YouTube no baja:** YouTube cambia seguido. Actualizá con `uv lock --upgrade-package yt-dlp`
  y volvé a abrir la app. También podés usar el archivo del vlog.
- **Videos privados:** no se pueden bajar. Ponelos como «no listado».

Bajá solo videos tuyos o que tengas permiso para usar.

## Desarrollo

`uv run pytest` corre las pruebas. El código está en `app/`: `transcribe` (voz a texto), `moments` (elección),
`reframe` (encuadre), `subtitles`, `render` (video final), `prefs` (estilo y gusto), `projects` (cola de trabajos) y `main` (servidor).

El detector de caras es [YuNet](https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet), con licencia MIT.
