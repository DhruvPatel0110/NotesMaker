import whisper

model = whisper.load_model("base")
result = model.transcribe("test_sound.mp3")

print(result["text"])