import subprocess
import time
from pathlib import Path
from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler

PROJECT_DIR = Path(r"C:\Users\minht\OneDrive\Desktop\dotadb\dota_project")
DATA_DIR = PROJECT_DIR / "data"

class CSVHandler(FileSystemEventHandler):
    def on_created(self, event):
        if event.is_directory:
            return

        if event.src_path.endswith(".csv"):
            print(f"New CSV detected: {event.src_path}")
            time.sleep(3)  # wait until file finishes writing

            subprocess.run(
                [
                    "python",
                    str(PROJECT_DIR / "load_experiment.py"),
                    "--dir",
                    str(DATA_DIR),
                ],
                cwd=str(PROJECT_DIR),
                check=False,
            )

handler = CSVHandler()
observer = Observer()
observer.schedule(handler, str(DATA_DIR), recursive=False)
observer.start()

print(f"Watching {DATA_DIR} for new CSV files...")

try:
    while True:
        time.sleep(1)
except KeyboardInterrupt:
    observer.stop()

observer.join()