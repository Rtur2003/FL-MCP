"""A finished song taken apart into stems by a separation model from the vault.

The model (HT Demucs) hears 7.8 s at a time. Neighbouring pieces overlap by a quarter and fade
into each other, as in Demucs itself. A song takes about as long as it plays, so the work goes on
in a thread and a call answers with the progress when it is not finished in time."""

import threading
import time
from pathlib import Path
from typing import Any

from fl_mcp import audio, clients, paths, vault

MAX_SECONDS = 600.0
WAIT_S = 45.0  # many clients give up on a call after a minute
_OVERLAP = 0.25


def _model() -> dict[str, Any]:
    """The separation model of the catalog."""
    found = [m for m in vault.load_catalog()["models"] if m.get("stems")]
    if not found:
        raise ValueError("the vault catalog has no separation model: update fl-mcp")
    return found[0]


def _session(spec: dict[str, Any], file: Path) -> Any:
    try:
        import onnxruntime as ort
    except ImportError:
        raise ValueError(
            f"separate needs onnxruntime: {clients.install_command('audio,ai')}"
        ) from None
    options = ort.SessionOptions()
    options.enable_mem_pattern = False  # 1 GB of memory instead of more, at the same speed
    try:
        return ort.InferenceSession(str(file), options, providers=["CPUExecutionProvider"])
    except Exception as exc:
        raise ValueError(
            f"{file.name} cannot be used ({str(exc)[:120]}): get it again with "
            "fl-mcp vault download --target stems --force"
        ) from None


class _Job(threading.Thread):
    """One song on its way through the model."""

    turn = threading.Lock()  # one at a time: each needs the whole processor

    def __init__(self, source: Path, folder: Path, spec: dict[str, Any], model: Path) -> None:
        super().__init__(name="fl-mcp-separate", daemon=True)
        self.source, self.folder, self.spec, self.model = source, folder, spec, model
        self.done = 0.0  # share of the song
        self.began: float | None = None
        self.answer: dict[str, Any] | None = None
        self.error: Exception | None = None

    def run(self) -> None:
        try:
            with self.turn:
                self.answer = self._separate()
        except Exception as exc:
            self.error = exc

    def usable(self) -> bool:
        """Still at work, or finished with its files where it put them."""
        if self.answer is None:
            return self.error is None
        return all(Path(s["file"]).is_file() for s in self.answer["stems"].values())

    def progress(self) -> dict[str, Any]:
        out: dict[str, Any] = {"running": True, "percent": round(100 * self.done)}
        if self.began and self.done:
            spent = time.monotonic() - self.began
            out["seconds_left"] = round(spent * (1 - self.done) / self.done)
        out["next"] = "call it again with the same path and out_dir for the result"
        return out

    def _separate(self) -> dict[str, Any]:
        np, signal, sf = audio._libs()
        x, fs = audio.load(self.source)
        seconds = len(x) / fs
        if seconds > MAX_SECONDS:
            raise ValueError(f"the file is {seconds:.0f} s long; separate takes up to 600 s")
        rate = int(self.spec["rate"])
        x = np.stack([x[:, 0], x[:, min(1, x.shape[1] - 1)]])
        if fs != rate:
            x = np.stack([audio._resample_1d(np, signal, side, fs, rate) for side in x])
        x = x.astype("float32")
        if not np.abs(x).max() > 1e-5:
            raise ValueError("the file is silent")
        session = _session(self.spec, self.model)
        self.began = time.monotonic()
        name, long = session.get_inputs()[0].name, int(self.spec["segment"])
        middle, spread = float(x.mean()), float(x.mean(axis=0).std() or x.std() or 1.0)
        step, total, names = int(long * (1 - _OVERLAP)), x.shape[1], self.spec["stems"]
        fade = np.minimum(np.arange(1, long + 1), np.arange(long, 0, -1)).astype("float32")
        fade /= fade.max()
        around = np.pad((x - middle) / spread, ((0, 0), (long, long)))
        mixed = np.zeros((len(names), 2, long), "float32")
        weight = np.zeros(long, "float32")
        rest = 0.0
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / "source.txt").write_text(f"{self.source}\n", encoding="utf-8")
        parts = [self.folder / f"{n}.part" for n in names]
        files = [sf.SoundFile(p, "w", rate, 2, "FLOAT", format="WAV") for p in parts]
        try:
            for at in range(0, total, step):
                size = min(long, total - at)
                early = (long - size) // 2  # a short last piece keeps the song around it
                piece = around[:, long + at - early :][:, :long]
                heard = session.run(None, {name: piece[None]})[0][0][:, :, early : early + size]
                mixed[:, :, :size] += heard * fade[:size]
                weight[:size] += fade[:size]
                ready = size if at + step >= total else step
                stems = mixed[:, :, :ready] / weight[:ready] * spread + middle / len(names)
                rest += float(((x[:, at : at + ready] - stems.sum(axis=0)) ** 2).sum())
                for file, stem in zip(files, stems, strict=True):
                    file.write(stem.T)
                mixed = np.pad(mixed[:, :, step:], ((0, 0), (0, 0), (0, step)))
                weight = np.pad(weight[step:], (0, step))
                self.done = min(1.0, (at + ready) / total)
                if ready == size:
                    break
        except BaseException:
            for file, part in zip(files, parts, strict=True):
                file.close()
                part.unlink(missing_ok=True)
            raise
        for file in files:
            file.close()
        whole = audio.loudness(x.T, rate)["lufs_i"]
        out: dict[str, Any] = {
            "file": str(self.source),
            "model": f"{self.spec['title']} ({self.spec['license']})",
            "folder": str(self.folder),
            "seconds": round(seconds, 1),
            "rate": rate,
            "mix_lufs": whole,
            "stems": {},
        }
        for name, part in zip(names, parts, strict=True):
            made = part.replace(self.folder / f"{name}.wav")
            y, _ = audio.load(made)
            out["stems"][name] = {
                "file": str(made),
                "lufs": audio.loudness(y, rate)["lufs_i"],
                "peak_db": audio.peaks(y)["peak_db"],
            }
        out["rest_db"] = audio._db((rest / float((x**2).sum())) ** 0.5)
        out["took_s"] = round(time.monotonic() - self.began)
        out["next"] = f"fl_audio action=masking path={self.folder}"
        return out


_JOBS: dict[tuple[str, int, str, str], _Job] = {}


def _folder(base: Path, source: Path) -> Path:
    """A folder named after the song. Two songs of one name (mix.wav) do not share it."""
    for n in range(1, 1000):
        folder = (base / (source.stem if n == 1 else f"{source.stem}-{n}")).resolve()
        note = folder / "source.txt"
        try:
            whose = {note.read_text(encoding="utf-8").strip()}
        except OSError:
            whose = {key[0] for key in _JOBS if key[2] == str(folder)}
            if not whose and folder.exists():
                continue  # a folder of the user's own: its files must not be written over
        if whose <= {str(source)}:
            return folder
    raise ValueError(f"too many songs named {source.stem} in {base}")


def run(
    path: str | Path, out_dir: str | Path | None = None, wait_s: float = WAIT_S
) -> dict[str, Any]:
    """Write one WAV per stem into a folder named after the song; the answer lists them."""
    spec = _model()
    model = paths.models_dir() / spec["filename"]
    if not model.is_file():
        return {
            "ok": False,
            "error": "no separation model in the vault, so nothing was separated",
            "model": f"{spec['title']} ({spec['license']}), {spec['bytes'] / 1e6:.0f} MB",
            "next": "fl-mcp vault download --target stems",
        }
    source = Path(path).expanduser().resolve()
    if not source.is_file():
        raise ValueError(f"file not found: {source}")
    base = Path(out_dir).expanduser() if out_dir else paths.data_dir() / "exports" / "stems"
    folder = _folder(base, source)
    key = (str(source), source.stat().st_mtime_ns, str(folder), str(model))
    job = _JOBS.get(key)
    if job is None or not job.usable():
        for old in [k for k in _JOBS if k[2] == str(folder)]:
            del _JOBS[old]  # its files are about to be written over
        job = _JOBS[key] = _Job(source, folder, spec, model)
        job.start()
    job.join(wait_s)
    if job.error is not None:
        del _JOBS[key]
        raise ValueError(str(job.error)) from job.error
    return job.answer or job.progress()
