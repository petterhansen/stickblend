"""Trackt eine Person in einem Video per YOLO11-Pose (COCO-17) und schreibt eine Pose-JSON fuer stickblend.mocap.

Aufruf:
    python stickblend/tools/track_pose.py input.mp4 out_pose.json
    python stickblend/tools/track_pose.py input.mp4 out_pose.json --model yolo11m-pose.pt --max-sec 8.0
"""
import argparse, json, os
import cv2
from ultralytics import YOLO


def track_video(video_path, out_json, model_name="yolo11m-pose.pt", conf=0.20, max_sec=None):
    cache_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".cache")
    os.makedirs(cache_dir, exist_ok=True)
    model_path = model_name if os.path.isabs(model_name) else os.path.join(cache_dir, model_name)
    model = YOLO(model_path)

    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        raise RuntimeError(f"Video konnte nicht geoeffnet werden: {video_path}")
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    W = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    H = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    max_frames = int(round(max_sec * fps)) if max_sec else None

    frames = []
    while max_frames is None or len(frames) < max_frames:
        ok, im = cap.read()
        if not ok:
            break
        res = model.predict(im, verbose=False, conf=conf)[0]
        if res.keypoints is not None and len(res.keypoints.xy) > 0:
            areas = (res.boxes.xyxy[:, 2] - res.boxes.xyxy[:, 0]) * (res.boxes.xyxy[:, 3] - res.boxes.xyxy[:, 1])
            bi = int(areas.argmax().item())
            frames.append({
                "xy": res.keypoints.xy[bi].cpu().numpy().tolist(),
                "cf": res.keypoints.conf[bi].cpu().numpy().tolist(),
            })
        else:
            frames.append(frames[-1] if frames else {"xy": [[0.0, 0.0]] * 17, "cf": [0.0] * 17})
    cap.release()

    os.makedirs(os.path.dirname(os.path.abspath(out_json)), exist_ok=True)
    with open(out_json, "w", encoding="utf-8") as f:
        json.dump({"fps": fps, "w": W, "h": H, "frames": frames}, f)
    print(f"TRACK_OK {out_json} frames={len(frames)} fps={fps:.2f} size={W}x{H}")


def main():
    ap = argparse.ArgumentParser(description="Video -> COCO-17 Pose-JSON fuer stickblend.mocap")
    ap.add_argument("video", help="Eingabe-Video (MP4/MOV/...)")
    ap.add_argument("out", help="Ausgabe-JSON (z. B. pose.json)")
    ap.add_argument("--model", default="yolo11m-pose.pt", help="YOLO-Pose-Modell (Standard: yolo11m-pose.pt)")
    ap.add_argument("--conf", type=float, default=0.20, help="Konfidenz-Schwelle (Standard: 0.20)")
    ap.add_argument("--max-sec", type=float, default=None, help="Optional: nur die ersten N Sekunden tracken")
    args = ap.parse_args()
    track_video(args.video, args.out, model_name=args.model, conf=args.conf, max_sec=args.max_sec)


if __name__ == "__main__":
    main()
