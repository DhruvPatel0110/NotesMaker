import sounddevice as sd
from scipy.io.wavfile import write

fs = 44100
seconds = 10

device_index = 1

print("Recording...")

audio = sd.rec(int(seconds * fs), samplerate=fs, channels=2, device=device_index)
sd.wait()

write("output.wav", fs, audio)

print("Saved as output.wav")