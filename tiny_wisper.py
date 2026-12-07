from faster_whisper import WhisperModel

# Загружаем самую маленькую мультиязычную модель
# Для CPU используйте device="cpu", compute_type="int8"
# Для GPU используйте device="cuda", compute_type="float16"
model = WhisperModel("tiny", device="cpu", compute_type="int8")

# Явно указываем язык "ru", чтобы снизить количество галлюцинаций
segments, info = model.transcribe("audio.mp3", language="ru", beam_size=5)

for segment in segments:
    print(f"[{segment.start:.2f}s] {segment.text}")
