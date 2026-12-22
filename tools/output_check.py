import sys, time
sys.path.insert(0, '.')
import numpy as np
from tempo import devices
print('platform call:', end=' ')
if sys.platform == 'win32':  # call directly, so errors are not swallowed
    import ctypes
    now = devices._win_default()
    enum = devices._win_enumerator()
    out = ctypes.c_void_p()
    hr = devices._call(enum, 4, (ctypes.c_int, 0), (ctypes.c_int, 0), (ctypes.c_void_p, ctypes.byref(out)))
    print('enumerator', bool(enum), 'GetDefaultAudioEndpoint', hex(hr & 0xffffffff))
    assert enum and (now or hr & 0xffffffff == 0x80070490)  # "element not found" = no sound card
    print('unknown device connected:', devices._win_connected('{0.0.0.00000000}.{00000000-0000-0000-0000-000000000000}'))
else:
    now = devices._mac_default()
    print('unknown device connected:', devices._mac_connected(999999))
print('default', now, 'connected', now and devices.is_connected(now))
t0 = time.time()
for _ in range(500):
    devices.default_output()
print('ms per check %.2f' % ((time.time() - t0) * 2))
got = []
w = devices.Watcher(lambda: now, lambda *a: got.append(a), 0.2)
time.sleep(1.5)
w.stop()
print('watcher', len(got), got[:1])
from tempo.player import Player
p = Player()
print(p.sd.query_devices())
if now is None:
    p.switch_output()  # the PortAudio restart itself
    print('NO SOUND CARD HERE'); sys.exit()
assert now.name and devices.is_connected(now) and got[0] == (now, None)
p.load(np.zeros((p.sr * 60, 2), np.float32)); p.seek(5); p.play(); time.sleep(1)
for sr in (p.sr, 96000, 44100):
    p.sr = sr
    a, t0 = p.position(), time.time()
    p.switch_output()
    d = time.time() - t0
    time.sleep(1)
    print('switched at', sr, 'in %.2fs' % d, p.playing, p.stream.active, p.error)
    assert p.playing and p.stream.active and not p.error
p.close()
print('ALL GOOD')
