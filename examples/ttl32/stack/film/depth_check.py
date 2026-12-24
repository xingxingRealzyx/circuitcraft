"""Repeat sampled frames after a subpixel camera nudge. No PCB simulation required."""

from pathlib import Path
import argparse, json, subprocess, tempfile
import numpy as np

HERE = Path(__file__).resolve().parent
WORK = HERE.parents[1] / "results/idc-film"


def run(folder, shader, offset):
    frames = np.fromfile(folder / "frames.bin", dtype=np.float32).reshape(-1, 24)
    shots = [
        11.0,
        13.4,
        15.0,
        16.9,
        18.4,
        19.9,
        20.36,
        20.91,
        21.71,
        22.6,
        24.3,
        26.1,
        27.5,
        29.7,
        31.4,
        32.9,
        35.0,
        36.0,
        38.0,
        48.0,
        54.7,
    ]
    cases = []
    # Translate the camera and its target together in camera-right direction.
    for t in shots:
        f = frames[round((t + offset) * 30)]
        altered = f.copy()
        view = f[4:7] - f[:3]
        d = np.cross(view, [0, 0, 1])
        delta = d / np.linalg.norm(d) * (np.linalg.norm(view) * 2 * f[7] / 1280 * 0.015625)
        altered[:3] += delta
        altered[4:7] += delta
        cases.extend([f, altered])
    summary = []
    with tempfile.TemporaryDirectory(prefix="ttl32-depth-") as tmp:
        root = Path(tmp)
        for p in [*folder.glob("*.bin"), folder / "tex", folder / "textures.txt"]:
            if p.name != "frames.bin":
                (root / p.name).symlink_to(p.resolve())
        np.array(cases).tofile(root / "frames.bin")
        with subprocess.Popen(
            [
                str((folder / "render").resolve()),
                str(shader.resolve()),
                "720",
                "1280",
                "0",
                str(len(cases)),
            ],
            cwd=tmp,
            stdout=subprocess.PIPE,
        ) as proc:
            for t in shots:
                chunk = proc.stdout.read(2 * 1280 * 720 * 4)
                a, b = np.frombuffer(chunk, dtype="uint8").reshape(2, 1280, 720, 4)[:, :, :, :3]
                diff = np.abs(a.astype("int16") - b)
                summary.append(
                    dict(
                        time=round(t + offset, 3),
                        mae=round(float(diff.mean()), 5),
                        high_delta_pixels=int((diff.max(axis=2) > 32).sum()),
                    )
                )
            assert proc.wait() == 0
    return dict(
        scope="1/64 pixel lateral translation at the focal plane. Includes natural edge and parallax changes.",
        width=720,
        height=1280,
        mean_absolute_delta=round(float(np.mean([q["mae"] for q in summary])), 5),
        high_delta_pixels=sum(q["high_delta_pixels"] for q in summary),
        samples=summary,
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--folder", type=Path, default=WORK)
    p.add_argument("--shader", type=Path, default=HERE / "studio.metal")
    p.add_argument("--offset", type=float, default=12)
    a = p.parse_args()
    result = run(a.folder, a.shader, a.offset)
    (a.folder / "depth-check.json").write_text(json.dumps(result, indent=2) + "\n")
    print(result["mean_absolute_delta"], result["high_delta_pixels"])
