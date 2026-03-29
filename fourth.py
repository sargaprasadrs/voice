#!/usr/bin/env python3
"""
fourth.py — LYLA Voice Controller for Raspberry Pi 5
Wake word: "start LYLA"
Commands: "orange" → first.py | "lemon" → second.py | "apple" → third.py
"""

import subprocess
import sys
import os
import time
import speech_recognition as sr
import pyttsx3


WAKE_PHRASE = "start lyla"

COMMANDS = {
    "orange": {"script": "first.py", "label": "Orange module"},
    "lemon": {"script": "second.py", "label": "Lemon module"},
    "apple": {"script": "third.py", "label": "Navigation assistant"},
}

MAX_RETRIES = 3
COMMAND_LISTEN_TIMEOUT = 7
COMMAND_PHRASE_LIMIT = 5
WAKE_PHRASE_LIMIT = 4


class VoiceController:

    def __init__(self):
        self.recognizer = sr.Recognizer()
        self.recognizer.dynamic_energy_threshold = True
        self.recognizer.pause_threshold = 0.8
        self.microphone = None
        self.engine = None
        self._init_tts()
        self._init_mic()

    # ── TTS ──────────────────────────────────────────────────────────

    def _init_tts(self):
        try:
            self.engine = pyttsx3.init()
            self.engine.setProperty("rate", 150)
            self.engine.setProperty("volume", 1.0)
            for v in self.engine.getProperty("voices"):
                if "en" in v.id.lower() or "english" in v.name.lower():
                    self.engine.setProperty("voice", v.id)
                    break
        except Exception as e:
            print(f"[TTS] Init failed: {e}")
            self.engine = None

    def speak(self, text):
        print(f"[LYLA] {text}")
        if not self.engine:
            self._init_tts()
        if self.engine:
            try:
                self.engine.say(text)
                self.engine.runAndWait()
            except Exception:
                self._init_tts()
                if self.engine:
                    try:
                        self.engine.say(text)
                        self.engine.runAndWait()
                    except Exception:
                        pass

    # ── Microphone ───────────────────────────────────────────────────

    def _init_mic(self):
        try:
            self.microphone = sr.Microphone()
            with self.microphone as source:
                print("[Mic] Calibrating for ambient noise...")
                self.recognizer.adjust_for_ambient_noise(source, duration=2)
            print("[Mic] Microphone ready")
        except Exception as e:
            print(f"[Mic] Error: {e}")
            self.microphone = None

    def listen(self, timeout=None, phrase_time_limit=5):
        if not self.microphone:
            self._init_mic()
            if not self.microphone:
                time.sleep(2)
                return None
        try:
            with self.microphone as source:
                audio = self.recognizer.listen(
                    source,
                    timeout=timeout,
                    phrase_time_limit=phrase_time_limit,
                )
            text = self.recognizer.recognize_google(audio).lower().strip()
            print(f"[Heard] '{text}'")
            return text
        except sr.WaitTimeoutError:
            return None
        except sr.UnknownValueError:
            return None
        except sr.RequestError as e:
            print(f"[Speech] API error: {e}")
            return None
        except OSError as e:
            print(f"[Mic] Device error: {e}")
            self.microphone = None
            time.sleep(2)
            return None
        except Exception as e:
            print(f"[Speech] Error: {e}")
            time.sleep(1)
            return None

    # ── Wake word ────────────────────────────────────────────────────

    def wait_for_wake_word(self):
        print("\n[LYLA] Idle — listening for 'start LYLA'...")
        while True:
            text = self.listen(timeout=None, phrase_time_limit=WAKE_PHRASE_LIMIT)
            if text and WAKE_PHRASE in text:
                print("[LYLA] ★ Wake word detected!")
                return

    # ── Command recognition ──────────────────────────────────────────

    def get_command(self):
        self.speak("I'm listening. Say orange, lemon, or apple.")

        for attempt in range(MAX_RETRIES):
            text = self.listen(
                timeout=COMMAND_LISTEN_TIMEOUT,
                phrase_time_limit=COMMAND_PHRASE_LIMIT,
            )

            if text is None:
                if attempt < MAX_RETRIES - 1:
                    self.speak("I didn't hear anything. Please try again.")
                continue

            for keyword, info in COMMANDS.items():
                if keyword in text:
                    return keyword, info

            if attempt < MAX_RETRIES - 1:
                self.speak(
                    f"I heard '{text}', but I need orange, lemon, or apple. Try again."
                )

        self.speak("No valid command received. Going back to standby.")
        return None, None

    # ── Script launcher ──────────────────────────────────────────────

    def run_script(self, script_name, label):
        script_dir = os.path.dirname(os.path.abspath(__file__))
        script_path = os.path.join(script_dir, script_name)

        if not os.path.isfile(script_path):
            self.speak(f"Error. The script {script_name} was not found.")
            return

        self.speak(f"Starting {label}.")
        print(f"[LYLA] Launching: {script_path}")

        try:
            result = subprocess.run([sys.executable, script_path], cwd=script_dir)
            print(f"[LYLA] {script_name} exited with code {result.returncode}")
        except KeyboardInterrupt:
            print(f"[LYLA] {script_name} interrupted by user")
        except Exception as e:
            print(f"[LYLA] Error running {script_name}: {e}")
            self.speak(f"{label} encountered an error.")

        # Re-init audio after subprocess may have used speakers/mic
        self._init_tts()
        self._init_mic()
        self.speak(f"{label} has finished. Returning to standby.")

    # ── Main loop ────────────────────────────────────────────────────

    def run(self):
        self.speak(
            "LYLA voice controller is ready. Say 'start LYLA' to begin."
        )

        while True:
            try:
                self.wait_for_wake_word()
                self.speak("Hello! How can I help?")

                keyword, info = self.get_command()
                if keyword and info:
                    self.run_script(info["script"], info["label"])

            except KeyboardInterrupt:
                print("\n[LYLA] Shutting down...")
                self.speak("Shutting down. Goodbye.")
                break
            except Exception as e:
                print(f"[LYLA] Unexpected error: {e}")
                time.sleep(3)


def main():
    controller = VoiceController()
    controller.run()


if __name__ == "__main__":
    main()