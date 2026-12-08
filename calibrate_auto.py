#!/usr/bin/env python3
"""
Automatic camera calibration (no clicking).

Finds the board in a clean frame from each camera and fits a homography
(board mm -> image px). Writes vision/homography.json and overlay images to
captures/debug/ so you can check the fit: the yellow rings and wires should sit
exactly on the real ones, and the red "20" should be next to the printed 20.

Usage (from the repo root, on the Pi):
    python3 calibrate_auto.py --use-saved   # use captures/clean/cam*_001.jpg
    python3 calibrate_auto.py               # grab fresh frames (no darts in the board!)
"""
import json
import sys
from pathlib import Path

import cv2
import numpy as np

from vision import calib

CFG = json.load(open("vision/cameras.json"))["cameras"]
OUT = Path("vision/homography.json")
DEBUG = Path("captures/debug")


def grab_frames():
    from picamera2 import Picamera2
    import time
    frames = {}
    for cid in CFG:
        cam = Picamera2(int(cid))
        cam.configure(cam.create_still_configuration(main={"size": (1920, 1080), "format": "RGB888"}))
        cam.start(); time.sleep(1.5)
        frames[cid] = cam.capture_array()   # RGB888 in picamera2 = BGR byte order, what OpenCV wants
        cam.stop(); cam.close()
    return frames


def main():
    if "--use-saved" in sys.argv:
        frames = {cid: cv2.imread(f"captures/clean/cam{cid}_001.jpg") for cid in CFG}
    else:
        frames = grab_frames()
    DEBUG.mkdir(parents=True, exist_ok=True)
    result = {}
    for cid, img in frames.items():
        if img is None:
            print(f"cam{cid}: no image"); continue
        H, cc = calib.calibrate(img, CFG[cid]["twenty_px"])
        bull = calib.project(H, [[0, 0]])[0]
        flag = "" if cc > 0.75 else "   <-- LOW, check the overlay"
        print(f"cam{cid}: fit score {cc:.3f}, bull at ({bull[0]:.0f}, {bull[1]:.0f}) px{flag}")
        result[cid] = {"H": H.tolist(), "score": round(float(cc), 4), "size": [img.shape[1], img.shape[0]]}
        cv2.imwrite(str(DEBUG / f"calib_cam{cid}.jpg"), calib.draw_overlay(img, H))
    OUT.write_text(json.dumps(result, indent=1))
    print(f"Saved {OUT}; overlays in {DEBUG}/calib_cam*.jpg")


if __name__ == "__main__":
    main()
