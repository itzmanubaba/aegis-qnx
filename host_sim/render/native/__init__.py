"""MuJoCo native offscreen renderer (EGL on GPU 1).  CLI: ``python -m render.native {live,replay,still,...}``.

Import order matters: :func:`render.native.gpu.configure` must run before anything imports ``mujoco`` so that
``MUJOCO_GL=egl`` and ``MUJOCO_EGL_DEVICE_ID`` take effect. The CLI does that; library users call it first.
"""
SCHEMA_SIDECAR = "aegis.render.v1"
LIVE_SOCK_NAME = "render_native.sock"   # $RUN/sub/<this>; plantd sends aegis.pose.v1 frames here
