Native MuJoCo replay (render.native, EGL on GPU 1) of the LIVE QNX v2 run 20261215T181112Z_c6395cb-dirty_bb38
(evidence: codelab/evidence/verify/20261215T181112Z_c6395cb-dirty_bb38_FAILED, verdict FAIL 10/15 held; I1/I2/I4 held).
Video (not committed, 7.5 MB): host_sim/runs/render-native-integrator/qnx_live_neural_bb38_split.mp4
sha256 df2adbc632f617649e11d835904ba7666d09bb6a6d47308a9bd6d49bcfb86c4d, 1920 frames, 64.00 s, 1920x1080 h264 30 fps.
Command: cd host_sim && MUJOCO_GL=egl .venv/bin/python -m render.native replay --run-dir runs/20261215T181112Z_c6395cb-dirty_bb38 --model-source world --gpu 1 --t0 0 --t1 64 --speed 1.0 --twins split --camera cam_hero --size 1920x1080 --fps 30 --out runs/render-native-integrator/qnx_live_neural_bb38_split.mp4
frame_20s.png / frame_45s.png: frames extracted with ffmpeg -ss 20 / -ss 45. Every frame is labelled REPLAY.
