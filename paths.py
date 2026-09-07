import os
import sys


def resource_base():
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return base
    return os.path.dirname(os.path.abspath(__file__))


def frontend_dir():
    return os.path.join(resource_base(), "frontend")


def frontend_file(name):
    return os.path.join(frontend_dir(), name)