import logging
import os
import sys

from PySide6.QtWidgets import QApplication

from backend import config_manager
from desktop.window import MainWindow

APP_NAME = "Agent Solis"
LOG_FILE = os.path.join(config_manager.APP_DATA_DIR, "Agent Solis.log")


def setup_logging():
    config_manager.ensure_app_data_dir()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[
            logging.FileHandler(LOG_FILE, encoding="utf-8"),
            logging.StreamHandler(),
        ],
    )


def main():
    setup_logging()
    config_manager.ensure_app_data_dir()

    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName(APP_NAME)

    window = MainWindow()
    window.show()

    sys.exit(app.exec())


if __name__ == "__main__":
    main()