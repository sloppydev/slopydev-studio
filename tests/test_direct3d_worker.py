"""Direct3D-V3 worker tests against a fake ComfyUI. No GPU, no network, no Unreal."""

from __future__ import annotations

import http.server
import json
import pathlib
import struct
import sys
import threading
import urllib.parse
from typing import Any, Dict, Iterator, List, Optional, Tuple

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
BRIDGE = ROOT / "Plugins" / "InfHeartUnreal" / "Content" / "Bridge"
sys.path.insert(0, str(BRIDGE))

import slopydev_comfyui_direct3d_worker as worker  # noqa: E402
import slopydev_direct3d_aim as d3daim  # noqa: E402
import slopydev_direct3d_graph as d3dgraph  # noqa: E402
import slopydev_direct3d_jobs as d3djobs  # noqa: E402

PIL_Image = pytest.importorskip("PIL.Image")


def workflow(name: str) -> Dict[str, Any]:
    return json.loads((BRIDGE / "workflows" / name).read_text(encoding="utf-8-sig"))


def glb(triangles: int, textured: bool = False) -> bytes:
    attributes = {"POSITION": 0, **({"TEXCOORD_0": 0} if textured else {})}
    doc = {
        "asset": {"version": "2.0"},
        "accessors": [{"count": 9, "min": [-0.4, -0.5, -0.3], "max": [0.4, 0.5, 0.3]}, {"count": triangles * 3}],
        "meshes": [{"primitives": [{"attributes": attributes, "indices": 1}]}],
        "images": [{}, {}, {}] if textured else [],
    }
    body = json.dumps(doc).encode()
    body += b" " * (-len(body) % 4)
    return b"glTF" + struct.pack("<II", 2, 20 + len(body)) + struct.pack("<I4s", len(body), b"JSON") + body


def png(color: int) -> bytes:
    import io
    buffer = io.BytesIO()
    image = PIL_Image.new("L", (64, 64), 0)
    image.paste(color, (16, 8, 48, 56))
    image.save(buffer, "PNG")
    return buffer.getvalue()


class FakeComfy:
    """Behaves like ComfyUI 0.49 for the routes the worker uses."""

    def __init__(self) -> None:
        self.submitted: List[Dict[str, Any]] = []
        self.history: Dict[str, Any] = {}
        self.running: List[Any] = []
        self.pending: List[Any] = []
        self.files: Dict[str, bytes] = {}
        self.interrupted: List[str] = []
        self.deleted: List[str] = []
        self.polls_until_done = 1
        self.node_errors: Dict[str, Any] = {}
        self.fail_finish = False
        self.gpu_failures = 0  # how many of the next runs fail
        self.gpu_message = "aimdo memory compile error"
        self.freed: List[Dict[str, Any]] = []
        self.object_info = json.loads((pathlib.Path(__file__).parent / "data" / "comfy_nodes.json").read_text("utf-8"))
        self.url = ""

    # -- what a run produces ------------------------------------------------
    def finish(self, prompt_id: str, graph: Dict[str, Any]) -> None:
        is_finish = "save" in graph
        if self.gpu_failures > 0:
            self.gpu_failures -= 1
            self.history[prompt_id] = {"prompt": [1, prompt_id, graph], "outputs": {}, "status": {
                "status_str": "error", "completed": False, "messages": [
                    ["execution_error", {"node_type": "KSampler", "exception_message": self.gpu_message}]]}}
            return
        if is_finish and self.fail_finish:
            self.history[prompt_id] = {"prompt": [1, prompt_id, graph], "outputs": {}, "status": {
                "status_str": "error", "completed": False, "messages": [
                    ["execution_error", {"node_type": "UnwrapMesh", "exception_message": "CUDA out of memory"}]]}}
            return
        outputs: Dict[str, Any] = {}
        for nid, node in graph.items():
            if node["class_type"] == "SaveGLB":
                name = f"{node['inputs']['filename_prefix']}_00001_.glb"
                self.files[name] = glb(24_000 if is_finish else 150_000, textured=is_finish)
                outputs[nid] = {"3d": [{"filename": name, "subfolder": "", "type": "output"}]}
            elif node["class_type"] in ("PreviewImage", "Preview3DAdvanced"):
                name = f"temp_{nid}" + (".glb" if node["class_type"] != "PreviewImage" else ".png")
                self.files[name] = glb(17_000_000) if name.endswith("glb") else png(255)
                views = sum(n["inputs"]["count"] for n in graph.values() if n["class_type"] == "CreateCameraOrbit")
                item = {"filename": name, "subfolder": "", "type": "temp"}
                outputs[nid] = {"images": [item] * (views if nid == "aim_views" else 1)}
        self.history[prompt_id] = {
            "prompt": [len(self.submitted), prompt_id, graph], "outputs": outputs,
            "status": {"status_str": "success", "completed": True, "messages": []}}


def make_handler(comfy: FakeComfy) -> type:
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_args: Any) -> None:
            pass

        def _json(self, body: Any, code: int = 200) -> None:
            raw = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            path, _sep, query = self.path.partition("?")
            if path == "/system_stats":
                self._json({"system": {"comfyui_version": "0.49.0"}, "devices": [{"name": "Fake"}]})
            elif path == "/object_info":
                self._json(comfy.object_info)
            elif path == "/queue":
                self._json({"queue_running": comfy.running, "queue_pending": comfy.pending})
                if comfy.running:
                    comfy.polls_until_done -= 1
                    if comfy.polls_until_done <= 0:
                        _n, pid, graph = comfy.running.pop(0)
                        comfy.finish(pid, graph)
            elif path == "/history":
                self._json(comfy.history)
            elif path.startswith("/history/"):
                pid = path.rsplit("/", 1)[1]
                self._json({pid: comfy.history[pid]} if pid in comfy.history else {})
            elif path == "/view":
                data = comfy.files.get(urllib.parse.parse_qs(query)["filename"][0])
                if data is None:
                    self._json({}, 404)
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            else:
                self._json({}, 404)

        def do_POST(self) -> None:
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if self.path == "/upload/image":
                name = raw.split(b'filename="')[1].split(b'"')[0].decode()
                self._json({"name": name, "subfolder": "slopydev"})
                return
            body = json.loads(raw)
            if self.path == "/prompt":
                comfy.submitted.append(body["prompt"])
                comfy.running.append([len(comfy.submitted), body["prompt_id"], body["prompt"]])
                self._json({"prompt_id": body["prompt_id"], "node_errors": comfy.node_errors})
            elif self.path == "/free":
                comfy.freed.append(body)
                self._json({})
            elif self.path == "/interrupt":
                comfy.interrupted.append(body["prompt_id"])
                self._json({})
            elif self.path == "/queue":
                comfy.deleted.extend(body["delete"])
                self._json({})
    return Handler


@pytest.fixture
def comfy(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> Iterator[FakeComfy]:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "appdata"))
    monkeypatch.setattr(d3djobs, "_ws_client", None)
    monkeypatch.setattr(d3djobs, "POLL_SEC", 0.02)
    monkeypatch.setattr(d3djobs, "FREE_WAIT_SEC", 0.01)
    monkeypatch.setattr(d3djobs, "MISSING_GRACE_SEC", 0.1)
    monkeypatch.setattr(d3djobs, "OFFLINE_GRACE_SEC", 0.1)
    fake = FakeComfy()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), make_handler(fake))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    fake.url = f"http://127.0.0.1:{server.server_address[1]}"
    yield fake
    server.shutdown()
    server.server_close()


def run(capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch, comfy: FakeComfy, *args: str) -> Dict[str, Any]:
    monkeypatch.setattr(sys, "argv", ["worker", *args, "--url", comfy.url])
    worker.main()
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    return {**lines[-1], "_events": lines[:-1]}


@pytest.fixture
def picture(tmp_path: pathlib.Path) -> pathlib.Path:
    path = tmp_path / "ref.png"
    PIL_Image.new("RGB", (64, 64), "white").save(path)
    return path


def single(capsys: Any, monkeypatch: Any, comfy: FakeComfy, picture: pathlib.Path, out: pathlib.Path, *extra: str) -> Dict[str, Any]:
    return run(capsys, monkeypatch, comfy, "single-view", "--image", str(picture), "--asset-name", "Egg", "--out-dir", str(out), *extra)


# ---------------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------------

def test_result_is_the_textured_game_mesh(comfy, capsys, monkeypatch, picture, tmp_path):
    result = single(capsys, monkeypatch, comfy, picture, tmp_path / "out")

    assert result["ok"], result
    assert result["triangles"] == 24_000 and result["textured"] and result["game_ready"]
    assert result["alignment"] == 1.0
    assert pathlib.Path(result["model_path"]).name == "Egg.glb"
    assert pathlib.Path(result["preview_path"]).is_file()


BOX = [(x, y, z) for x in (-0.4, 0.4) for y in (-0.5, 0.5) for z in (-0.3, 0.3)]


def finish_cameras(comfy: FakeComfy) -> Dict[str, Tuple[float, float]]:
    graph = next(g for g in comfy.submitted if "save" in g)
    return {name: (graph[name]["inputs"]["mode.yaw"], graph[name]["inputs"]["mode.pitch"])
            for name in ("camera_front", "camera_mirror")}


def test_turned_picture_is_projected_from_its_own_angle(comfy, capsys, monkeypatch, picture, tmp_path):
    def score(_picture: pathlib.Path, views: List[pathlib.Path]) -> List[float]:
        sweep = d3daim.COARSE if len(views) == len(d3daim.COARSE.angles()) else d3daim.fine_sweep(25.0, 20.0)
        wanted = (25.0, 20.0) if sweep is d3daim.COARSE else (27.0, 18.0)
        return [0.9 if angle == wanted else 0.0 for angle in sweep.angles()]
    monkeypatch.setattr(d3daim, "read_glb_points", lambda _path: BOX)
    monkeypatch.setattr(d3daim, "score_views", score)

    result = single(capsys, monkeypatch, comfy, picture, tmp_path)

    assert result["textured"] and result["warnings"] == []
    assert (result["picture_yaw"], result["picture_pitch"]) == (27.0, 18.0)
    assert finish_cameras(comfy) == {"camera_front": (27.0, 18.0), "camera_mirror": (207.0, -18.0)}


def test_angle_check_failing_still_textures_from_the_front(comfy, capsys, monkeypatch, picture, tmp_path):
    def unreadable(_path: pathlib.Path) -> None:
        raise ValueError("broken mesh")
    monkeypatch.setattr(d3daim, "read_glb_points", unreadable)

    result = single(capsys, monkeypatch, comfy, picture, tmp_path)

    assert result["textured"] and "broken mesh" in result["warnings"][0]
    assert finish_cameras(comfy) == {"camera_front": (0.0, 0.0), "camera_mirror": (180.0, 0.0)}


def test_old_job_never_returns_the_coarse_preview(comfy, capsys, monkeypatch, tmp_path):
    """The original bug: a 17.8M-triangle temp preview was listed before the refined mesh."""
    graph = workflow("direct3d11_single_full_api.json")
    graph["422"]["inputs"]["filename_prefix"] = "slopydev_Golden"
    comfy.finish("old", graph)
    comfy.history["old"]["outputs"] = dict(sorted(comfy.history["old"]["outputs"].items(), key=lambda kv: kv[0] != "478"))

    result = run(capsys, monkeypatch, comfy, "fetch-job", "--prompt-id", "old", "--out-dir", str(tmp_path), "--texture", "false")

    assert result["ok"] and result["triangles"] == 150_000
    assert result["asset_name"] == "Golden"


def test_only_previews_is_a_failure():
    files = [d3djobs.ComfyFile("preview3d_advanced_1.glb", "", "temp", "478")]
    assert d3djobs.choose_meshes(files) == (None, None)


def test_failed_texture_pass_keeps_the_sculpt(comfy, capsys, monkeypatch, picture, tmp_path):
    comfy.fail_finish = True
    result = single(capsys, monkeypatch, comfy, picture, tmp_path)

    assert result["ok"] and not result["textured"] and not result["game_ready"]
    assert result["triangles"] == 150_000
    assert "texture pass failed" in result["warnings"][-1] and "low_8gb" in result["warnings"][-1]


@pytest.mark.parametrize("message", ["aimdo memory compile error", "CUDA out of memory", "cuDNN error: CUDA error 999",
                                     "Allocation on device failed, not enough memory"])
def test_a_graphics_memory_failure_is_cleared_and_tried_once_more(comfy, capsys, monkeypatch, picture, tmp_path, message):
    comfy.gpu_failures, comfy.gpu_message = 1, message
    result = single(capsys, monkeypatch, comfy, picture, tmp_path)

    assert result["ok"] and result["textured"], result
    assert comfy.freed == [{"unload_models": True}]  # keeps the finished steps, so the second run is shorter
    assert any("trying once more" in str(e.get("stage")) for e in result["_events"])
    sculpts = [e["prompt_id"] for e in result["_events"] if str(e.get("stage", "")).startswith("Queued in ComfyUI")]
    assert len(sculpts) == 2 and result["prompt_id"] == sculpts[-1]


def test_a_second_graphics_failure_stops_and_says_what_to_do(comfy, capsys, monkeypatch, picture, tmp_path):
    comfy.gpu_failures = 5
    result = single(capsys, monkeypatch, comfy, picture, tmp_path)

    assert not result["ok"] and len(comfy.submitted) == 2
    assert "Restart ComfyUI" in str(result)


def test_other_failures_are_not_repeated(comfy, capsys, monkeypatch, picture, tmp_path):
    comfy.gpu_failures, comfy.gpu_message = 5, "The picture shows a mushroom room with no shape"
    result = single(capsys, monkeypatch, comfy, picture, tmp_path)

    assert not result["ok"] and len(comfy.submitted) == 1 and comfy.freed == []
    assert "memory" not in str(result.get("error"))


# ---------------------------------------------------------------------------
# Waiting
# ---------------------------------------------------------------------------

def test_waiting_in_the_queue_does_not_use_up_the_run_limit(comfy, capsys, monkeypatch, tmp_path):
    comfy.pending = [[1, "job", {}]]
    seen: List[Dict[str, Any]] = []

    def release(event: Dict[str, Any]) -> None:
        seen.append(event)
        if event.get("status") == "queued" and sum(e.get("status") == "queued" for e in seen) == 5:
            comfy.pending = []
            comfy.finish("job", {})
    monkeypatch.setattr(d3djobs, "emit_event", release)

    entry = d3djobs.follow_prompt(comfy.url, "job", d3djobs.Progress({}, "job", 0, 9, "x"), "c", None, run_limit_sec=0.0)

    assert entry["status"]["status_str"] == "success"


def test_run_limit_keeps_the_job_and_says_how_to_resume(comfy, capsys, monkeypatch, picture, tmp_path):
    comfy.polls_until_done = 10_000
    result = single(capsys, monkeypatch, comfy, picture, tmp_path, "--timeout", "0")

    assert not result["ok"] and result["resumable"]
    assert result["prompt_id"] in result["error"]
    assert comfy.interrupted == []


def test_unknown_prompt_fails_fast(comfy, capsys, monkeypatch, tmp_path):
    result = run(capsys, monkeypatch, comfy, "fetch-job", "--prompt-id", "nope", "--out-dir", str(tmp_path))
    assert not result["ok"] and "does not know" in result["error"]


def test_comfyui_closing_is_reported(monkeypatch):
    monkeypatch.setattr(d3djobs, "POLL_SEC", 0.02)
    monkeypatch.setattr(d3djobs, "OFFLINE_GRACE_SEC", 0.05)
    monkeypatch.setattr(d3djobs, "comfy_http_json", lambda *_a, **_k: (0, {}, "refused"))
    with pytest.raises(d3djobs.JobError) as caught:
        d3djobs.follow_prompt("http://x", "p", d3djobs.Progress({}, "p", 0, 9, "x"), "c")
    assert "stopped answering" in str(caught.value)


def test_fetch_latest_finds_the_newest_slopydev_job(comfy):
    def graph(prefix: str) -> Dict[str, Any]:
        return {"1": {"class_type": "SaveGLB", "inputs": {"filename_prefix": prefix}}}
    for number, (pid, prefix) in enumerate([("a", "slopydev_One"), ("b", "slopydev_Two"),
                                            ("c", "slopydev_Two_final"), ("d", "3d/SomeoneElse")]):
        comfy.history[pid] = {"prompt": [number, pid, graph(prefix)]}
    assert d3djobs.find_latest_prompt(comfy.url) == "b"


def test_half_broken_workflow_is_cancelled_not_run(comfy, capsys, monkeypatch, picture, tmp_path):
    comfy.node_errors = {"319": {"errors": [{"message": "Value not in list", "details": "unet_name"}]}}
    comfy.polls_until_done = 10_000
    result = single(capsys, monkeypatch, comfy, picture, tmp_path)
    assert not result["ok"] and "UNETLoader: Value not in list" in result["error"]
    assert len(comfy.interrupted) == 1


@pytest.mark.parametrize("where, expected", [("running", "interrupted"), ("pending", "deleted")])
def test_cancel_touches_only_its_own_job(comfy, where, expected):
    comfy.polls_until_done = 99
    setattr(comfy, where, [[1, "mine", {}], [2, "other", {}]])
    assert d3djobs.cancel_prompt(comfy.url, "mine")
    assert getattr(comfy, expected) == ["mine"]


# ---------------------------------------------------------------------------
# Workflow patching
# ---------------------------------------------------------------------------

def test_single_view_graph_has_no_other_branch_or_previews():
    patched = d3dgraph.patch_sculpt_graph(workflow("direct3d11_single_full_api.json"), color_ref="c.png", clay_ref="g.png")
    kinds = [n["class_type"] for n in patched.graph.values()]
    text = json.dumps(patched.graph)

    assert not {"Preview3DAdvanced", "PreviewImage", "ComfySwitchNode", "Pixal3DMultiViewConditioning"} & set(kinds)
    assert "PA_" not in text and "pixal3d" not in text
    assert {n["inputs"]["image"] for n in patched.graph.values() if n["class_type"] == "LoadImage"} == {"c.png", "g.png"}
    assert patched.final_resolution == 1536 and patched.warnings == []


def test_all_links_survive_pruning():
    for name in ("direct3d11_single_full_api.json", "direct3d11_single_lowvram_api.json", "direct3d11_multiview_api.json"):
        sheet = "s.png" if "multiview" in name else ""
        graph = d3dgraph.patch_sculpt_graph(workflow(name), color_ref="c", clay_ref="g", sheet_ref=sheet).graph
        links = [v[0] for n in graph.values() for v in n["inputs"].values() if d3dgraph._is_link(v)]
        assert links and all(link in graph for link in links), name


def test_low_vram_stops_at_1024():
    patched = d3dgraph.patch_sculpt_graph(workflow("direct3d11_single_full_api.json"), color_ref="c", vram_profile="low_8gb")
    assert patched.final_resolution == 1024
    assert "direct3d_v3_1.1_1536" not in json.dumps(patched.graph)


@pytest.mark.parametrize("generator", ["ve_shape", "pixal3d"])
def test_generator_that_is_not_there_is_reported(generator):
    patched = d3dgraph.patch_sculpt_graph(workflow("direct3d11_single_full_api.json"), color_ref="c", base_generator=generator)
    assert patched.base_generator == "trellis2"
    assert generator in patched.warnings[0]


def test_sculpt_saves_safe_mesh_and_bake_source():
    graph = d3dgraph.patch_sculpt_graph(workflow("direct3d11_single_full_api.json"), color_ref="c", filename_prefix="slopydev_A").graph
    saved = {n["inputs"]["filename_prefix"]: graph[n["inputs"]["mesh"][0]]["inputs"]["target_face_count"]
             for n in graph.values() if n["class_type"] == "SaveGLB"}
    assert saved == {"slopydev_A": d3dgraph.SAFE_IMPORT_FACES, "slopydev_A_highpoly": d3dgraph.HIGHPOLY_FACES}


def test_seed_only_changes_when_asked():
    raw = workflow("direct3d11_single_full_api.json")
    seeds = lambda g: {n["inputs"]["seed"] for n in g.values() if n["class_type"] == "KSampler"}  # noqa: E731
    assert seeds(d3dgraph.patch_sculpt_graph(raw, color_ref="c", seed=-1).graph) == {56, 42, 2026}
    assert seeds(d3dgraph.patch_sculpt_graph(raw, color_ref="c", seed=7).graph) == {7}


# ---------------------------------------------------------------------------
# 4-view sheets
# ---------------------------------------------------------------------------

def make_sheet(path: pathlib.Path, views: List[Any], size: Any = (2000, 500)) -> pathlib.Path:
    sheet = PIL_Image.new("RGB", size, (229, 229, 229))
    for left, right in views:
        sheet.paste((120, 60, 30), (left, 50, right, 450))
    sheet.save(path)
    return path


def test_sheet_with_uneven_views_is_cut_between_them(tmp_path):
    views = [(50, 650), (800, 1000), (1100, 1650), (1800, 1950)]
    boxes, how = worker.detect_sheet_boxes(make_sheet(tmp_path / "s.png", views))
    assert how == "detected"
    for (left, right), (x, _y, w, h) in zip(views, boxes):
        assert x <= left and right <= x + w and h == 500
    assert sum(b[2] for b in boxes) == 2000


def test_sheet_that_cannot_be_split_uses_equal_quarters(tmp_path):
    boxes, how = worker.detect_sheet_boxes(make_sheet(tmp_path / "s.png", [(50, 1900)]))
    assert how == "equal_quarters" and [b[2] for b in boxes] == [500] * 4


def test_multi_view_crops_follow_the_sheet(comfy, capsys, monkeypatch, tmp_path):
    views = [(50, 650), (800, 1000), (1100, 1650), (1800, 1950)]
    sheet = make_sheet(tmp_path / "s.png", views)
    result = run(capsys, monkeypatch, comfy, "multi-view", "--sheet", str(sheet), "--asset-name", "Orc", "--out-dir", str(tmp_path))
    assert result["ok"], result
    sculpt, finish = comfy.submitted
    crops = lambda g: sorted(n["inputs"]["crop_region"]["x"] for n in g.values() if n["class_type"] == "ImageCropV2")  # noqa: E731
    assert crops(sculpt) == crops(finish) == sorted(b[0] for b in worker.detect_sheet_boxes(sheet)[0])
    yaws = {k: n["inputs"]["mode.yaw"] for k, n in finish.items() if k.startswith("camera_")}
    assert yaws == {"camera_front": 0.0, "camera_left": 90.0, "camera_back": 180.0, "camera_right": 270.0}


# ---------------------------------------------------------------------------
# Health and settings
# ---------------------------------------------------------------------------

def test_health_lists_only_generators_that_work(comfy):
    report = worker.build_health_report(comfy.url)
    assert report["availableGenerators"] == ["trellis2"]
    assert report["readyForSingleView"] and report["readyForMultiView"] and report["canTexture"]


def test_health_names_missing_model_files(comfy):
    comfy.object_info["UNETLoader"]["input"]["required"]["unet_name"] = [["other.safetensors"], {}]
    report = worker.build_health_report(comfy.url)
    assert not report["readyForSingleView"]
    assert "trellis_2_int8_convrot.safetensors" in report["missingModels"]


def test_settings_keep_the_toggle_and_drop_the_plugin_path(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    worker.config_path().parent.mkdir(parents=True)
    worker.config_path().write_text(json.dumps({"always_use_direct3d": True, "custom": 1}), encoding="utf-8")

    worker.save_config({"workflow_dir": r"W:\UE\Engine\Plugins\Marketplace\InfHeartUnreal\Content\Bridge\workflows"})

    stored = json.loads(worker.config_path().read_text(encoding="utf-8"))
    assert stored["always_use_direct3d"] is True and stored["custom"] == 1
    assert "workflow_dir" not in stored
    assert worker.load_config()["workflow_dir"] == str(BRIDGE / "workflows")


def test_two_pictures_with_one_name_do_not_overwrite_each_other(comfy, picture):
    names = {worker.comfy_upload_image(comfy.url, picture)[1] for _ in range(2)}
    assert len(names) == 2


# ---------------------------------------------------------------------------
# "Smart free 3D"
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("args, blocked", [
    (["text-to-3d", "--prompt", "x", "--out-dir", "o"], True),
    (["text-to-3d", "--prompt", "x", "--out-dir", "o", "--from-cockpit"], False),
    (["download-task", "--task-id", "t", "--out-dir", "o"], False),
])
def test_switch_blocks_new_paid_jobs_only(monkeypatch, tmp_path, capsys, args, blocked):
    import slopydev_tripo_worker as tripo
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(sys, "argv", ["tripo", *args])
    ran: List[str] = []
    monkeypatch.setattr(tripo, "cmd_generate", lambda *_a: ran.append("generate") or 0)
    monkeypatch.setattr(tripo, "cmd_download_task", lambda *_a: ran.append("download") or 0)

    assert tripo.main() == 0  # switch never set
    worker.save_config({"always_use_direct3d": True})
    ran.clear()
    tripo.main()

    assert (ran == []) == blocked
    said = capsys.readouterr().out
    assert ("no credits spent" in said) == blocked
    assert ("build simple shapes yourself" in said) == blocked


def test_target_faces_default_comes_from_settings():
    assert worker.resolve_target_faces(-1, {"default_target_polycount": 12000}) == 12000
    assert worker.resolve_target_faces(0, {"default_target_polycount": 12000}) == 0


def test_progress_during_texture_pass_keeps_the_sculpt_id(comfy, capsys, monkeypatch, picture, tmp_path):
    comfy.polls_until_done = 3
    result = single(capsys, monkeypatch, comfy, picture, tmp_path)
    ids = {e["prompt_id"] for e in result["_events"] if e.get("prompt_id")}
    assert ids == {result["prompt_id"]}


def test_transparent_background_becomes_plain_grey(tmp_path):
    cutout = PIL_Image.new("RGBA", (40, 40), (0, 0, 0, 0))
    cutout.paste((200, 50, 20, 255), (10, 10, 30, 30))
    cutout.save(tmp_path / "cut.png")
    flat = worker.without_transparency(tmp_path / "cut.png", tmp_path)
    with PIL_Image.open(flat) as im:
        assert im.mode == "RGB" and im.getpixel((0, 0)) == (229, 229, 229) and im.getpixel((20, 20)) == (200, 50, 20)
    PIL_Image.new("RGB", (4, 4)).save(tmp_path / "solid.png")
    assert worker.without_transparency(tmp_path / "solid.png", tmp_path) == tmp_path / "solid.png"


def test_a_round_object_gets_its_sides_from_the_front_picture(comfy, capsys, monkeypatch, picture, tmp_path):
    monkeypatch.setattr(d3daim, "read_glb_points", lambda _path: BOX)
    monkeypatch.setattr(d3daim, "score_views", lambda _picture, views: [0.0] * len(views))
    monkeypatch.setattr(d3daim, "is_round", lambda _points: True)

    result = single(capsys, monkeypatch, comfy, picture, tmp_path)

    graph = next(g for g in comfy.submitted if "save" in g)
    yaws = sorted(node["inputs"]["mode.yaw"] % 360 for name, node in graph.items()
                  if name in ("camera_front", "camera_mirror", "camera_side_left", "camera_side_right"))
    assert result["textured"] and yaws == [0.0, 90.0, 180.0, 270.0]
    assert len(graph["pictures"]["inputs"]) == len(graph["masks"]["inputs"]) == len(graph["cameras"]["inputs"]) == 4


def test_other_objects_do_not_get_a_front_on_their_sides(comfy, capsys, monkeypatch, picture, tmp_path):
    monkeypatch.setattr(d3daim, "read_glb_points", lambda _path: BOX)
    monkeypatch.setattr(d3daim, "score_views", lambda _picture, views: [0.0] * len(views))

    single(capsys, monkeypatch, comfy, picture, tmp_path)

    assert not any("side_" in name for name in next(g for g in comfy.submitted if "save" in g))
