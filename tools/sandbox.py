"""What the checks need to run anywhere without touching the Tempo you use: a made-up sound card, and a library
and settings of their own. Import this before anything from tempo."""
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ['QT_QPA_PLATFORM'] = 'offscreen'


class Stream:
    latency = 0.0
    active = True

    def __init__(self, callback=None, **k):
        self.callback = callback

    start = stop = close = abort = lambda self: None


sd = types.ModuleType('sounddevice')
sd.query_devices = lambda kind=None: {'default_samplerate': 44100.0}
sd.OutputStream = Stream
sd._terminate = sd._initialize = lambda: None
sys.modules['sounddevice'] = sd


def separate(app, folder):
    """Give tempo.app its library and settings in this folder."""
    from PySide6.QtCore import QSettings
    os.makedirs(folder, exist_ok=True)
    real = app.data_dir
    for module in list(sys.modules.values()):  # every part of Tempo that asks for the folder
        if getattr(module, 'data_dir', None) is real:
            module.data_dir = lambda: folder
    app.QSettings = lambda *a: QSettings(os.path.join(folder, 'settings.ini'), QSettings.IniFormat)
