"""Entry: `python -m app.worker` runs the polling worker until interrupted."""
from .worker import loop

if __name__ == "__main__":
    loop()
