"""AEGIS-QNX renderers owned by the render-native stream (contract §5.11).

`render.native` renders the MuJoCo world offscreen with EGL on GPU 1 (live snapshots, replays to MP4, stills).
Nothing in here simulates physics: every pose comes from a recorded plantlog or a live pose frame.
"""
