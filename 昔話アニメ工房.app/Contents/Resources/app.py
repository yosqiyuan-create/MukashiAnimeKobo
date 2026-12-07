"""
昔話アニメ工房 v2.0.0  by Urushihara
日本の昔話を、動く水彩画の英語アニメ動画にする Mac アプリ。
シーン分析は Web版 Claude とのコピペ方式。有料API・課金サービスは一切使わない。
"""
import os
import sys
import json
import re
import threading
import time
import queue
import traceback
import logging
import shutil
import unicodedata
import subprocess
import webbrowser
from datetime import datetime
from logging.handlers import RotatingFileHandler

import customtkinter as ctk
from tkinter import filedialog, messagebox

# ==========================================
# アプリ設定
# ==========================================
APP_NAME    = "昔話アニメ工房"
APP_AUTHOR  = "Urushihara"
APP_VERSION = "2.0.0"   # Info.plist の CFBundleVersion と必ず一緒に上げる
APP_TITLE   = f"{APP_NAME}  by {APP_AUTHOR}  v{APP_VERSION}"
WIN_WIDTH   = 900
WIN_HEIGHT  = 780

# シーン分析で開く Web版 Claude
CLAUDE_NEW_URL = "https://claude.ai/new"

# 作業フォルダ（v2.0.0 から ~/Documents/昔話アニメ工房 に変更）
BASE_DIR     = os.path.expanduser("~/Documents/昔話アニメ工房")
OLD_BASE_DIR = os.path.expanduser("~/Documents/昔話水彩画ジェネレーター")
LOG_DIR      = os.path.join(BASE_DIR, "logs")
LOG_PATH     = os.path.join(LOG_DIR, "app.log")
CONFIG_PATH  = os.path.join(BASE_DIR, "config.json")

# 半自動ワークフロー用のプロジェクトフォルダ
PROJECTS_DIR = os.path.join(BASE_DIR, "projects")

# 「今後の共通ルール」（毎回のシーン分析の指示文に反映される、作品をまたぐ恒久メモ）
HOUSE_RULES_PATH = os.path.join(BASE_DIR, "house_rules.txt")

# progress.json の形式の版（読み込み時の互換判定に使う）
PROGRESS_FORMAT_VERSION = 2


# ==========================================
# ログ（~/Documents/昔話アニメ工房/logs/app.log）
# ==========================================
logger = logging.getLogger("mukashi_anime")


def setup_logging():
    """エラーの記録先を用意する。失敗してもアプリは止めない"""
    if logger.handlers:
        return
    logger.setLevel(logging.INFO)
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        handler = RotatingFileHandler(LOG_PATH, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
        logger.addHandler(handler)
    except Exception:
        logger.addHandler(logging.StreamHandler())


setup_logging()


# ==========================================
# ffmpeg の場所（Finder から起動すると PATH が最小なので、場所を直接指定する）
# ==========================================
FFMPEG_CANDIDATES = [
    "/opt/homebrew/bin/ffmpeg",
    "/usr/local/bin/ffmpeg",
    "/usr/bin/ffmpeg",
]


def find_ffmpeg():
    for p in FFMPEG_CANDIDATES:
        if os.path.exists(p) and os.access(p, os.X_OK):
            return p
    return None


_FFMPEG_PATH = find_ffmpeg()
if _FFMPEG_PATH and not os.environ.get("IMAGEIO_FFMPEG_EXE"):
    # MoviePy（imageio-ffmpeg）にこの ffmpeg を使わせる。無ければ imageio-ffmpeg 同梱の物が使われる
    os.environ["IMAGEIO_FFMPEG_EXE"] = _FFMPEG_PATH


# ==========================================
# エラーを日本語で説明する
# ==========================================
def explain_error(exc):
    """
    例外から（原因, 直し方）の日本語の文を作る。
    分からない種類のエラーは、汎用の文と「全文をコピー」での相談を案内する。
    """
    msg = str(exc)
    low = msg.lower()
    if isinstance(exc, FileNotFoundError):
        return ("必要なファイルが見つかりませんでした。",
                "ファイルを移動・削除していないか確認してください。画像なら取り込み直してください。")
    if isinstance(exc, PermissionError):
        return ("ファイルやフォルダに書き込む許可がありません。",
                "書類フォルダ（~/Documents/昔話アニメ工房）が読み取り専用になっていないか確認してください。")
    if isinstance(exc, MemoryError) or "out of memory" in low:
        return ("Mac のメモリが足りなくなりました。",
                "ほかのアプリを閉じてから、もう一度お試しください。")
    if isinstance(exc, ModuleNotFoundError) or isinstance(exc, ImportError):
        return (f"必要な部品が入っていません（{getattr(exc, 'name', '') or msg}）。",
                "アプリを一度終了（⌘Q）して開き直すと、足りない部品が自動で入ります。"
                "直らない場合は logs/install.log を確認してください。")
    if isinstance(exc, OSError) and ("no space" in low or getattr(exc, "errno", None) == 28):
        return ("Mac の空き容量が足りません。",
                "不要なファイルを削除して空き容量を増やしてから、もう一度お試しください。")
    if isinstance(exc, UnicodeDecodeError):
        return ("テキストファイルの文字コードを読めませんでした。",
                "テキストエディットで開き、「UTF-8」で保存し直してから読み込んでください。")
    if isinstance(exc, json.JSONDecodeError):
        return ("保存データ（progress.json など）が壊れています。",
                "同じフォルダの progress_backup_*.json（控え）から戻せる場合があります。")
    if "ffmpeg" in low:
        return ("動画を書き出す部品（ffmpeg）が動きませんでした。",
                "ターミナルで brew install ffmpeg を実行してから、もう一度お試しください。")
    return ("予期しないエラーが起きました。",
            "もう一度お試しください。繰り返す場合は「全文をコピー」で内容をコピーして相談してください。")


def with_retry(func, *args, tries=2, wait=1.5, **kwargs):
    """失敗したら自動で最大 tries 回までやり直す（通信・生成など一時的な失敗向け）"""
    last = None
    for attempt in range(tries + 1):
        try:
            return func(*args, **kwargs)
        except Exception as e:  # noqa: BLE001
            last = e
            logger.warning("やり直し %d/%d: %s", attempt + 1, tries, e)
            if attempt < tries:
                time.sleep(wait)
    raise last


# ==========================================
# 旧フォルダ（昔話水彩画ジェネレーター）からの引っ越し
# ==========================================
def old_data_exists():
    return os.path.isdir(os.path.join(OLD_BASE_DIR, "projects")) or \
        os.path.isdir(os.path.join(OLD_BASE_DIR, "kame_oyaji"))


def copy_old_data():
    """旧フォルダの projects / kame_oyaji / house_rules.txt を新しいフォルダへコピーする（元は消さない）"""
    copied = []
    for name in ("projects", "kame_oyaji"):
        src = os.path.join(OLD_BASE_DIR, name)
        dst = os.path.join(BASE_DIR, name)
        if os.path.isdir(src):
            shutil.copytree(src, dst, dirs_exist_ok=True)
            copied.append(name)
    src_rules = os.path.join(OLD_BASE_DIR, "house_rules.txt")
    if os.path.exists(src_rules) and not os.path.exists(HOUSE_RULES_PATH):
        os.makedirs(BASE_DIR, exist_ok=True)
        shutil.copy2(src_rules, HOUSE_RULES_PATH)
        copied.append("house_rules.txt")
    return copied


def load_house_rules():
    """共通ルール（house_rules.txt）を読み込む。無ければ空文字を返す"""
    if os.path.exists(HOUSE_RULES_PATH):
        try:
            with open(HOUSE_RULES_PATH, "r", encoding="utf-8") as f:
                return f.read().strip()
        except Exception:
            return ""
    return ""


def append_house_rule(text):
    """共通ルールに1件追記する（重複そのままでも害はないので単純追記）"""
    text = text.strip()
    if not text:
        return
    os.makedirs(os.path.dirname(HOUSE_RULES_PATH), exist_ok=True)
    existing = load_house_rules()
    combined = (existing + "\n\n---\n\n" + text) if existing else text
    with open(HOUSE_RULES_PATH, "w", encoding="utf-8") as f:
        f.write(combined)
    return combined

# 亀親父（全話共通ホストキャラクター）素材フォルダ
# ref_images/kame_oyaji_master.png（キャラクターシート）と
# sets/set0N/{intro,outro}/frame_XX.png（パラパラ漫画セット）を保管する
KAME_DIR = os.path.join(BASE_DIR, "kame_oyaji")


def get_kame_dirs(set_number):
    """
    亀親父素材一式のパスを組み立てる（全話共通・setごとに独立）。
    kame_oyaji/{ref_images/, sets/set0N/{intro,outro}/, prompts_set0N.txt, progress_kame.json}
    """
    set_tag = f"set{int(set_number):02d}"
    base = KAME_DIR
    dirs = {
        "base": base,
        "ref_images": os.path.join(base, "ref_images"),
        "master_ref": os.path.join(base, "ref_images", "kame_oyaji_master.png"),
        "thumbnail_pose": os.path.join(base, "ref_images", "kame_oyaji_thumbnail_pose.png"),
        "set_base": os.path.join(base, "sets", set_tag),
        "intro": os.path.join(base, "sets", set_tag, "intro"),
        "outro": os.path.join(base, "sets", set_tag, "outro"),
        "prompts_txt": os.path.join(base, "sets", set_tag, "prompts.txt"),
        "progress_json": os.path.join(base, "sets", set_tag, "progress.json"),
    }
    os.makedirs(dirs["ref_images"], exist_ok=True)
    os.makedirs(dirs["intro"], exist_ok=True)
    os.makedirs(dirs["outro"], exist_ok=True)
    return dirs


def get_project_dirs(title):
    """
    タイトルからプロジェクトフォルダ一式のパスを組み立てる。
    projects/<タイトル>/{progress.json, prompts.txt, input_images/, output/}
    """
    safe_title = re.sub(r'[\\/:*?"<>|]', "_", title.strip() or "untitled")
    base = os.path.join(PROJECTS_DIR, safe_title)
    dirs = {
        "base": base,
        "progress_json": os.path.join(base, "progress.json"),
        "prompts_txt": os.path.join(base, "prompts.txt"),
        "narration_txt": os.path.join(base, "narration.txt"),
        "input_images": os.path.join(base, "input_images"),
        "output": os.path.join(base, "output"),
        "review_notes": os.path.join(base, "review_notes.txt"),
    }
    os.makedirs(dirs["input_images"], exist_ok=True)
    os.makedirs(dirs["output"], exist_ok=True)
    return dirs


def write_prompts_txt(scenes, path, title):
    """
    画像生成ツールに貼り付けるための、絵のプロンプト一覧をテキストファイルに書き出す。
    """
    lines = [
        f"『{title}』 絵のプロンプト一覧",
        "=" * 60,
        "",
        "【使い方】",
        "1. 下の「プロンプト」を1つずつ画像生成ツールに貼り付けて、絵を作ってください",
        "2. アプリの③の一覧で、そのシーンの「📥 取り込む」から画像を選ぶと、正しい名前で取り込まれます",
        "3. 全シーン終わったら、アプリの「絵を確認する」でそろっているか確認できます",
        "",
        "=" * 60,
        "",
    ]
    for scene in scenes:
        scene_id = scene["scene_id"]
        filename = f"scene_{scene_id:02d}.png"
        lines.append(f"■ シーン{scene_id}　→　ファイル名: {filename}")
        lines.append(f"演出: {scene.get('effect_type', 'ken_burns_only')} ／ 雰囲気: {scene.get('mood', 'calm')}"
                     f" ／ 余韻: {scene.get('linger_seconds', 0)}秒")
        lines.append("")
        lines.append("プロンプト:")
        lines.append(build_image_prompt(scene))
        lines.append("")
        lines.append("-" * 60)
        lines.append("")

    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return path


def check_input_images(scenes, input_images_dir):
    """
    input_images フォルダに、各シーンの画像が揃っているかチェックする。
    通常シーン：scene_XX.png が1枚あればOK。
    ポーズ違いシーン（scene["pose_prompts"]が設定されている場合）：
      scene_XX_pose_01.png 〜 scene_XX_pose_NN.png が全て揃っていればOK
      （見つかったものは scene["pose_image_paths"] に格納し、image_path は先頭のものにしておく）
    背景レイヤー（scene["layer_prompts"]が設定されている場合、任意）：
      scene_XX_layer_01.png 〜 scene_XX_layer_NN.png が全て揃っていれば scene["layer_image_paths"] に格納する
      （奥行き用の追加演出のため、揃っていなくてもシーン自体は「揃っている」扱いにできる＝必須ではない）
    戻り値: (揃っているシーンidリスト, 不足しているシーンidリスト)
    """
    found = []
    missing = []
    for scene in scenes:
        scene_id = scene["scene_id"]

        layer_prompts = scene.get("layer_prompts")
        if layer_prompts:
            layer_paths = []
            for idx in range(1, len(layer_prompts) + 1):
                p = os.path.join(input_images_dir, f"scene_{scene_id:02d}_layer_{idx:02d}.png")
                if not os.path.exists(p):
                    break
                layer_paths.append(p)
            scene["layer_image_paths"] = layer_paths if len(layer_paths) == len(layer_prompts) else []

        pose_prompts = scene.get("pose_prompts")
        if pose_prompts:
            pose_paths = []
            for idx in range(1, len(pose_prompts) + 1):
                p = os.path.join(input_images_dir, f"scene_{scene_id:02d}_pose_{idx:02d}.png")
                if os.path.exists(p):
                    pose_paths.append(p)
            if len(pose_paths) >= len(pose_prompts):
                scene["pose_image_paths"] = pose_paths
                scene["image_path"] = pose_paths[0]
                found.append(scene_id)
                scene["status"] = "completed"
                continue
            # v2.0.0 からポーズ違いは本編で使わないため、そろっていなければ通常の1枚の絵で判定する
            scene["pose_image_paths"] = []

        filename = f"scene_{scene_id:02d}.png"
        path = os.path.join(input_images_dir, filename)
        if os.path.exists(path):
            found.append(scene_id)
            scene["image_path"] = path
            scene["status"] = "completed"
        else:
            missing.append(scene_id)
            scene["status"] = "pending"
    return found, missing


def _generate_ink_reveal_field(size, num_blobs=22, seed=None):
    """
    にじみ演出用：複数の「滲みの種」からランダムに広がる距離場を1枚生成する。
    値が小さいほど早く到達＝早くその部分の絵が現れる。0〜1に正規化して返す。
    """
    import numpy as np
    w, h = size
    rng = np.random.default_rng(seed)
    ys, xs = np.mgrid[0:h, 0:w]
    field = np.full((h, w), np.inf, dtype=np.float32)
    seed_points = rng.integers(0, [w, h], size=(num_blobs, 2))
    seed_times = rng.uniform(0, 1, size=num_blobs)  # 種ごとに滲み始めるタイミングをずらす
    for (sx, sy), t0 in zip(seed_points, seed_times):
        dist = np.sqrt((xs - sx) ** 2 + (ys - sy) ** 2)
        effective = dist + t0 * max(w, h) * 0.6
        field = np.minimum(field, effective)
    field = field / field.max()
    return field


def create_ink_dissolve_intro(image_path, duration=2.5, out_size=(1280, 720), fps=24, seed=None):
    """
    冒頭演出：真っ白な和紙に水彩絵の具がじわっと滲んで絵が完成していくオープニング。
    PIL + numpy のみで実装（API不要・無料）。
    """
    import numpy as np
    from PIL import Image, ImageFilter
    from moviepy import VideoClip

    img = Image.open(image_path).convert("RGB").resize(out_size, Image.LANCZOS)
    img_arr = np.array(img).astype(np.float32)

    washi_arr = np.full((out_size[1], out_size[0], 3), (250, 246, 235), dtype=np.float32)

    reveal_field = _generate_ink_reveal_field(out_size, num_blobs=22, seed=seed)

    def make_frame(t):
        progress = min(t / duration, 1.0)
        threshold = progress * 1.15  # 最後まで確実に絵が完成するよう少し余裕を持たせる
        raw_mask = (reveal_field <= threshold).astype(np.float32)

        mask_img = Image.fromarray((raw_mask * 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(radius=6))
        mask = (np.array(mask_img).astype(np.float32) / 255.0)[..., None]

        frame = washi_arr * (1 - mask) + img_arr * mask
        return frame.astype(np.uint8)

    return VideoClip(make_frame, duration=duration).with_fps(fps)



def composite_gimmick_item(base_image_path, item_image_path, output_path,
                            position=(0.5, 0.5), scale=0.3):
    """
    水彩画(base_image_path)の上に、実写アイテム画像(item_image_path、背景透過PNG推奨)を
    指定位置・サイズで合成する（1話に1回だけ登場させる「実写コラージュ仕掛け」用）。

    position: (x比率, y比率) 0〜1。画像サイズに対する割合で、アイテムの中心位置を指定する
              （例: (0.5, 0.5) は中央、(0.75, 0.6) は右下寄り）。
    scale:    アイテム画像の幅を、背景画像の横幅に対する比率で指定する（例: 0.3 = 横幅の30%）。
    """
    from PIL import Image

    base = Image.open(base_image_path).convert("RGBA")
    item = Image.open(item_image_path).convert("RGBA")

    base_w, base_h = base.size
    item_w, item_h = item.size

    target_w = max(1, int(base_w * scale))
    target_h = max(1, int(item_h * (target_w / item_w)))
    item_resized = item.resize((target_w, target_h), Image.LANCZOS)

    px, py = position
    cx = int(base_w * px)
    cy = int(base_h * py)
    paste_x = cx - target_w // 2
    paste_y = cy - target_h // 2

    composed = base.copy()
    composed.alpha_composite(item_resized, (paste_x, paste_y))

    composed.convert("RGB").save(output_path)
    return output_path


def composite_kame_thumbnail(base_image_path, kame_pose_path, output_path,
                              corner="bottom_right", scale=0.22, margin=0.03):
    """
    サムネイル用のメイン絵(base_image_path)の隅に、亀親父の小さなポーズ画像
    (kame_pose_path、背景透過PNG必須)を控えめに合成する。
    composite_gimmick_item() を、隅配置用のposition計算でラップしたもの。

    corner: "bottom_right" / "bottom_left" / "top_right" / "top_left"
    scale:  亀親父の幅を、サムネ横幅に対する比率で指定（小さめを推奨、既定22%）
    margin: 画面端からの余白（サムネ横幅に対する比率）
    """
    corner_positions = {
        "bottom_right": (1 - margin - scale / 2, 1 - margin - scale / 2),
        "bottom_left": (margin + scale / 2, 1 - margin - scale / 2),
        "top_right": (1 - margin - scale / 2, margin + scale / 2),
        "top_left": (margin + scale / 2, margin + scale / 2),
    }
    position = corner_positions.get(corner, corner_positions["bottom_right"])
    return composite_gimmick_item(base_image_path, kame_pose_path, output_path,
                                   position=position, scale=scale)


def create_gimmick_flash_clip(item_image_path, duration=0.5, out_size=(1280, 720), fps=24):
    """
    実写アイテムを画面いっぱいに一瞬だけ差し込む「フラッシュ挿入」演出クリップを作る。
    水彩画の世界に、1カットだけ超リアルな実写が紛れ込むシュールな演出用。
    """
    import numpy as np
    from PIL import Image
    from moviepy import ImageClip, CompositeVideoClip
    from moviepy.video.fx import FadeIn, FadeOut

    item = Image.open(item_image_path).convert("RGB")
    item_w, item_h = item.size
    target_w, target_h = out_size
    cover = max(target_w / item_w, target_h / item_h)
    resized = item.resize((max(1, int(item_w * cover)), max(1, int(item_h * cover))), Image.LANCZOS)
    w2, h2 = resized.size
    left = max(0, (w2 - target_w) // 2)
    top = max(0, (h2 - target_h) // 2)
    cropped = resized.crop((left, top, left + target_w, top + target_h))

    base_clip = ImageClip(np.array(cropped)).with_duration(duration)
    fade = min(duration * 0.2, 0.15)
    base_clip = base_clip.with_effects([FadeIn(fade), FadeOut(fade)])

    canvas = CompositeVideoClip([base_clip], size=out_size).with_duration(duration)
    return canvas


def create_gimmick_rolling_overlay(item_image_path, duration=3.0, out_size=(1280, 720),
                                    direction="right_to_left", item_scale=0.10, y_position=0.78,
                                    total_rotations=3.0, fps=24):
    """
    実写アイテム（例：おむすび、柿など丸い物）が画面を回転しながら転がって
    通過するオーバーレイクリップを作る（例：おむすびころりんのおむすびが本物のように転がる）。
    シーンのKen Burns背景クリップの上に重ねて使う（CompositeVideoClipで合成）。
    背景透過PNG推奨。透明部分はそのまま背景が透けて見える。

    direction: "right_to_left" または "left_to_right"
    item_scale: アイテムの直径を、画面横幅に対する比率で指定
    y_position: 転がる高さ（画面縦方向の比率、0=上端 1=下端。地面付近を想定し既定0.78）
    total_rotations: durationの間に何回転するか（回転が速いほど勢いよく転がる印象になる）
    """
    import numpy as np
    from PIL import Image
    from moviepy import VideoClip

    item = Image.open(item_image_path).convert("RGBA")
    target_w, target_h = out_size

    diameter = max(1, int(target_w * item_scale))
    item_resized = item.resize((diameter, diameter), Image.LANCZOS)

    margin = diameter  # 画面外から登場し、画面外へ抜けていく
    start_x = target_w + margin if direction == "right_to_left" else -margin
    end_x = -margin if direction == "right_to_left" else target_w + margin
    center_y = int(target_h * y_position)

    def make_frame(t):
        canvas = Image.new("RGBA", out_size, (0, 0, 0, 0))
        progress = min(max(t / duration, 0.0), 1.0)
        x = start_x + (end_x - start_x) * progress
        angle = (-1 if direction == "right_to_left" else 1) * 360 * total_rotations * progress
        rotated = item_resized.rotate(angle, resample=Image.BICUBIC, expand=False)
        paste_x = int(x - diameter / 2)
        paste_y = int(center_y - diameter / 2)
        canvas.alpha_composite(rotated, (paste_x, paste_y))
        return np.array(canvas)[:, :, :3]

    def make_mask_frame(t):
        canvas = Image.new("RGBA", out_size, (0, 0, 0, 0))
        progress = min(max(t / duration, 0.0), 1.0)
        x = start_x + (end_x - start_x) * progress
        angle = (-1 if direction == "right_to_left" else 1) * 360 * total_rotations * progress
        rotated = item_resized.rotate(angle, resample=Image.BICUBIC, expand=False)
        paste_x = int(x - diameter / 2)
        paste_y = int(center_y - diameter / 2)
        canvas.alpha_composite(rotated, (paste_x, paste_y))
        alpha = np.array(canvas)[:, :, 3].astype(np.float64) / 255.0
        return alpha

    clip = VideoClip(make_frame, duration=duration).with_fps(fps)
    mask_clip = VideoClip(make_mask_frame, duration=duration, is_mask=True).with_fps(fps)
    clip = clip.with_mask(mask_clip)
    return clip


# ==========================================
# 環境エフェクト（花びら・光の粒・水面のゆらめき・木漏れ日）
# Ken Burnsクリップの上にCompositeVideoClipで重ねる透過オーバーレイ。
# scene["effect_type"] に応じて assemble_video() 内から自動的に適用される
# （PIL + numpy + moviepy のみで実装、API不要・コスト0円）。
# ==========================================

def _make_petal_sprite(size=28):
    """花びら（桜吹雪）風の柔らかい楕円スプライトを1枚作る"""
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.ellipse([size * 0.15, size * 0.05, size * 0.85, size * 0.78], fill=(247, 202, 212, 215))
    return img


def _make_light_mote_sprite(size=20):
    """蛍・光の粒風の、中心が明るく縁がぼやける柔らかい光の玉を1枚作る"""
    import numpy as np
    from PIL import Image
    ys, xs = np.mgrid[0:size, 0:size]
    cx, cy = size / 2, size / 2
    dist = np.sqrt((xs - cx) ** 2 + (ys - cy) ** 2) / (size / 2)
    alpha = np.clip(1 - dist, 0, 1) ** 2
    arr = np.zeros((size, size, 4), dtype=np.uint8)
    arr[..., 0] = 255
    arr[..., 1] = 240
    arr[..., 2] = 190
    arr[..., 3] = (alpha * 220).astype(np.uint8)
    return Image.fromarray(arr, mode="RGBA")


def create_particle_overlay_clip(duration=3.0, out_size=(1280, 720), fps=24, seed=None,
                                  kind="petals", count=16):
    """
    花びら（桜吹雪）または光の粒（蛍・神秘的な光）が画面をゆっくり漂う透過オーバーレイクリップ。
    effect_type = "particle_overlay" のシーンで、Ken Burnsクリップの上に重ねて使う。
    kind: "petals"（花びらが舞い落ちる） / "light"（光の粒が漂い上る）
    """
    import numpy as np
    from PIL import Image
    from moviepy import VideoClip

    rng = np.random.default_rng(seed)
    target_w, target_h = out_size
    sprite = _make_light_mote_sprite() if kind == "light" else _make_petal_sprite()
    sp_w, sp_h = sprite.size

    n = count
    start_x = rng.uniform(0, target_w, size=n)
    start_y = rng.uniform(-target_h * 0.3, target_h * 0.9, size=n)
    drift_x = rng.uniform(-40, 40, size=n)
    fall_speed = rng.uniform(target_h * 0.10, target_h * 0.28, size=n)
    spin_speed = rng.uniform(-90, 90, size=n)
    phase = rng.uniform(0, 2 * np.pi, size=n)
    scale = rng.uniform(0.6, 1.3, size=n)
    direction = -1 if kind == "light" else 1  # 光の粒は上へ漂う、花びらは下へ舞い落ちる

    def positions(t):
        y = (start_y + direction * fall_speed * t) % (target_h + sp_h * 2) - sp_h
        x = start_x + drift_x * np.sin(t * 0.6 + phase)
        return x, y

    def render(t):
        canvas = Image.new("RGBA", out_size, (0, 0, 0, 0))
        xs, ys = positions(t)
        for i in range(n):
            s = sprite.resize(
                (max(1, int(sp_w * scale[i])), max(1, int(sp_h * scale[i]))), Image.LANCZOS
            )
            r = s.rotate((spin_speed[i] * t) % 360, expand=True)
            canvas.alpha_composite(r, (int(xs[i]), int(ys[i])))
        return canvas

    def make_frame(t):
        return np.array(render(t))[:, :, :3]

    def make_mask_frame(t):
        return np.array(render(t))[:, :, 3].astype(np.float64) / 255.0

    clip = VideoClip(make_frame, duration=duration).with_fps(fps)
    mask_clip = VideoClip(make_mask_frame, duration=duration, is_mask=True).with_fps(fps)
    clip = clip.with_mask(mask_clip)
    return clip


def create_water_shimmer_overlay_clip(duration=3.0, out_size=(1280, 720), fps=24, seed=None,
                                       band_y_ratio=(0.62, 0.98), num_streaks=6):
    """
    水面のゆらめき（反射光がキラキラ揺れる）を表現する透過オーバーレイクリップ。
    画面下部を「水面」とみなし、明るい光の筋が横にゆらぎながら明滅する。
    effect_type = "water_ripple_bleed" のシーンで使う。
    """
    import numpy as np
    from moviepy import VideoClip

    rng = np.random.default_rng(seed)
    target_w, target_h = out_size
    y0 = int(target_h * band_y_ratio[0])
    y1 = int(target_h * band_y_ratio[1])
    band_h = max(1, y1 - y0)

    streak_y = rng.uniform(0, 1, size=num_streaks)
    streak_speed = rng.uniform(0.6, 1.4, size=num_streaks)
    streak_phase = rng.uniform(0, 2 * np.pi, size=num_streaks)
    streak_width = rng.uniform(target_w * 0.08, target_w * 0.22, size=num_streaks)

    ys_band, xs_band = np.mgrid[0:band_h, 0:target_w]
    _cache = {}

    def alpha_band_at(t):
        key = round(t, 4)
        if key in _cache:
            return _cache[key]
        alpha_band = np.zeros((band_h, target_w), dtype=np.float32)
        for i in range(num_streaks):
            cy = streak_y[i] * band_h
            wobble = np.sin(t * streak_speed[i] * 1.5 + streak_phase[i]) * band_h * 0.12
            cx = ((t * streak_speed[i] * 40 + streak_phase[i] * 60) % (target_w + streak_width[i])) - streak_width[i] / 2
            dist_y = (ys_band - (cy + wobble)) / (band_h * 0.06)
            dist_x = (xs_band - cx) / streak_width[i]
            glow = np.exp(-(dist_y ** 2)) * np.clip(1 - np.abs(dist_x), 0, 1)
            twinkle = 0.6 + 0.4 * np.sin(t * 3.0 + streak_phase[i] * 2)
            alpha_band = np.maximum(alpha_band, glow * twinkle)
        _cache.clear()  # 直近1フレーム分だけ覚えておけば十分（メモリ節約）
        _cache[key] = alpha_band
        return alpha_band

    def make_frame(t):
        alpha_band = alpha_band_at(t)
        canvas = np.zeros((target_h, target_w, 3), dtype=np.uint8)
        color = np.array([255, 250, 225], dtype=np.float32)
        canvas[y0:y1, :, :] = (color[None, None, :] * alpha_band[..., None]).astype(np.uint8)
        return canvas

    def make_mask_frame(t):
        alpha_band = alpha_band_at(t)
        mask = np.zeros((target_h, target_w), dtype=np.float64)
        mask[y0:y1, :] = np.clip(alpha_band, 0, 1) * 0.55  # 強すぎて絵が白飛びしないよう抑える
        return mask

    clip = VideoClip(make_frame, duration=duration).with_fps(fps)
    mask_clip = VideoClip(make_mask_frame, duration=duration, is_mask=True).with_fps(fps)
    clip = clip.with_mask(mask_clip)
    return clip


def _make_komorebi_sprite(size=180):
    """木漏れ日1つ分の、輪郭がぼやけた柔らかい光の丸を作る"""
    import numpy as np
    from PIL import Image, ImageFilter
    ys, xs = np.mgrid[0:size, 0:size]
    cx, cy = size / 2, size / 2
    dist = np.sqrt((xs - cx) ** 2 + (ys - cy) ** 2) / (size / 2)
    alpha = np.clip(1 - dist, 0, 1) ** 1.6
    arr = np.zeros((size, size, 4), dtype=np.uint8)
    arr[..., 0] = 255
    arr[..., 1] = 250
    arr[..., 2] = 210
    arr[..., 3] = (alpha * 160).astype(np.uint8)
    return Image.fromarray(arr, mode="RGBA").filter(ImageFilter.GaussianBlur(radius=size * 0.12))


def create_komorebi_overlay_clip(duration=3.0, out_size=(1280, 720), fps=24, seed=None, count=6):
    """
    木漏れ日（葉の隙間から差し込む柔らかい光）が漂いながら明滅する透過オーバーレイ。
    ろうそくの火・月明かりのシーンにも流用できる、ふわっとした光の揺らぎ表現。
    effect_type = "lighting_flicker" のシーンで使う。
    """
    import numpy as np
    from PIL import Image
    from moviepy import VideoClip

    rng = np.random.default_rng(seed)
    target_w, target_h = out_size
    sprite = _make_komorebi_sprite()
    sp_w, sp_h = sprite.size

    cx0 = rng.uniform(0, target_w, size=count)
    cy0 = rng.uniform(0, target_h * 0.7, size=count)
    drift = rng.uniform(8, 22, size=count)
    speed = rng.uniform(0.15, 0.4, size=count)
    phase = rng.uniform(0, 2 * np.pi, size=count)
    scale = rng.uniform(0.7, 1.5, size=count)

    def positions(t):
        xs = cx0 + drift * np.sin(t * speed + phase)
        ys = cy0 + drift * 0.6 * np.cos(t * speed * 0.8 + phase)
        flick = 0.55 + 0.45 * np.sin(t * 1.3 + phase * 1.7)
        return xs, ys, flick

    def render(t, mask_pass=False):
        canvas = Image.new("RGBA", out_size, (0, 0, 0, 0))
        xs, ys, flick = positions(t)
        for i in range(count):
            s = sprite.resize(
                (max(1, int(sp_w * scale[i])), max(1, int(sp_h * scale[i]))), Image.LANCZOS
            )
            alpha_scale = flick[i] * (0.7 if mask_pass else 1.0)
            r, g, b, a = s.split()
            a = a.point(lambda v, sc=alpha_scale: int(v * sc))
            s = Image.merge("RGBA", (r, g, b, a))
            paste_x = int(xs[i] - s.size[0] / 2)
            paste_y = int(ys[i] - s.size[1] / 2)
            canvas.alpha_composite(s, (paste_x, paste_y))
        return canvas

    def make_frame(t):
        return np.array(render(t))[:, :, :3]

    def make_mask_frame(t):
        return np.array(render(t, mask_pass=True))[:, :, 3].astype(np.float64) / 255.0

    clip = VideoClip(make_frame, duration=duration).with_fps(fps)
    mask_clip = VideoClip(make_mask_frame, duration=duration, is_mask=True).with_fps(fps)
    clip = clip.with_mask(mask_clip)
    return clip


# effect_type ごとに、どの環境エフェクト生成関数を使うかの対応表
ENVIRONMENTAL_EFFECT_BUILDERS = {
    "particle_overlay": lambda duration, out_size, fps, seed, reason: create_particle_overlay_clip(
        duration=duration, out_size=out_size, fps=fps, seed=seed,
        kind="light" if any(k in (reason or "") for k in ["蛍", "ほたる", "光の粒"]) else "petals"
    ),
    "water_ripple_bleed": lambda duration, out_size, fps, seed, reason: create_water_shimmer_overlay_clip(
        duration=duration, out_size=out_size, fps=fps, seed=seed
    ),
    "lighting_flicker": lambda duration, out_size, fps, seed, reason: create_komorebi_overlay_clip(
        duration=duration, out_size=out_size, fps=fps, seed=seed
    ),
}


def apply_environmental_overlay(clip, effect_type, effect_reason, duration, out_size, fps, seed):
    """
    scene["effect_type"] に対応する環境エフェクト（花びら・光の粒・水面のゆらめき・木漏れ日）が
    あれば、Ken Burnsクリップ(clip)の上に重ねて返す。対応する演出が無ければ何もせずそのまま返す。
    エフェクト生成に失敗しても、動画自体は元のclipのまま継続する。
    """
    builder = ENVIRONMENTAL_EFFECT_BUILDERS.get(effect_type)
    if not builder:
        return clip
    try:
        from moviepy import CompositeVideoClip
        overlay = builder(duration, out_size, fps, seed, effect_reason)
        return CompositeVideoClip([clip, overlay], size=out_size).with_duration(duration)
    except Exception:
        return clip


# ==========================================
# マルチカット（1枚の絵から「全景」と「寄りのアップ」の2カットを作る）
# ==========================================

# マルチカットを適用しない演出タイプ（すでにそれ自体が強い画づくりのため、
# カットを割るとかえって効果が薄まる・意図と衝突するもの）
MULTICUT_EXCLUDED_EFFECTS = {"frame_break_2_5d", "freeze_stamp", "slow_fadeout"}


def create_closeup_crop(image_path, output_path, width_ratio=0.55, height_ratio=0.55, center=(0.5, 0.42)):
    """
    1枚の水彩画から、キャラクター中心を想定した「寄り」の範囲を切り出して保存する。
    AIによる被写体検出は使わず、画面中央よりやや上（構図上、顔が来やすい位置）を
    固定比率で切り抜く軽量な手法（コスト0円）。
    """
    from PIL import Image
    img = Image.open(image_path).convert("RGB")
    w, h = img.size
    cw, ch = max(1, int(w * width_ratio)), max(1, int(h * height_ratio))
    cx, cy = int(w * center[0]), int(h * center[1])
    left = max(0, min(w - cw, cx - cw // 2))
    top = max(0, min(h - ch, cy - ch // 2))
    img.crop((left, top, left + cw, top + ch)).save(output_path)
    return output_path


# ==========================================
# パラパラ漫画（flipbook）調の高速マルチカット
# 1枚の水彩画から「切り取り方」の違う複数コマを作り、約1秒ごとに
# 硬いカット（クロスフェード無し）で切り替えることで、静止画1枚でも
# 紙芝居的なテンポ感（コマ送り感）を出す。追加の画像生成は不要（コスト0円）。
# ==========================================
FLIPBOOK_CROP_SHOTS = [
    {"name": "wide",         "center": (0.50, 0.50), "w": 1.00, "h": 1.00},
    {"name": "upper_third",  "center": (0.50, 0.32), "w": 0.72, "h": 0.62},
    {"name": "left_detail",  "center": (0.30, 0.48), "w": 0.55, "h": 0.55},
    {"name": "right_detail", "center": (0.70, 0.48), "w": 0.55, "h": 0.55},
    {"name": "lower_third",  "center": (0.50, 0.70), "w": 0.72, "h": 0.55},
    {"name": "tight_center", "center": (0.50, 0.40), "w": 0.38, "h": 0.38},
]


def get_flipbook_shots(crop_scale=1.0):
    """
    FLIPBOOK_CROP_SHOTSを、指定したクロップ倍率(crop_scale)でスケールしたコピーを返す。
    crop_scale: 1.0=既定の寄り具合。小さいほど「アップ」が強くなる（寄る）、
                大きいほど元の画角に近くなる（0.5〜1.3程度を想定、内部で0.2〜1.0にクランプ）。
    "wide"（全景）はスケール対象外（常に画角そのまま）。
    """
    shots = []
    for shot in FLIPBOOK_CROP_SHOTS:
        if shot["w"] >= 0.999 and shot["h"] >= 0.999:
            shots.append(shot)
            continue
        scaled_w = min(1.0, max(0.2, shot["w"] * crop_scale))
        scaled_h = min(1.0, max(0.2, shot["h"] * crop_scale))
        shots.append({**shot, "w": scaled_w, "h": scaled_h})
    return shots


def apply_paper_flip_jitter(clip, seed=0, amplitude_px=2.0):
    """
    パラパラ漫画のコマに「紙をめくっている感（手描きの微振動）」を加える：
      ・X/Y方向への微小な位置ズレ（±amplitude_pxのゆらぎ）
      ・微小な回転（振れ幅はamplitude_pxに比例、目安 ±0.4〜1.0度）
      ・明暗のわずかなチラつき（フリッカー）
    amplitude_px<=0 の場合は何もせず元のclipをそのまま返す（エフェクトOFF）。
    フレームごとに周波数の異なるサイン波を組み合わせ、疑似ランダムだが滑らかすぎない
    「揺れ」を作る（PIL + numpyのみ・コスト0円）。
    """
    if amplitude_px is None or amplitude_px <= 0:
        return clip

    import numpy as np
    from PIL import Image

    rng = np.random.default_rng(seed)
    freqs = rng.uniform(7.0, 15.0, size=3)
    phases = rng.uniform(0, 2 * np.pi, size=7)
    rotation_deg = min(1.2, max(0.3, amplitude_px * 0.4))
    flicker_strength = min(0.08, amplitude_px * 0.018)
    margin_scale = 1.0 + min(0.12, (amplitude_px + rotation_deg * 2) / 100.0 + 0.02)

    def transform(get_frame, t):
        frame = get_frame(t)
        img = Image.fromarray(frame)
        w, h = img.size
        big = img.resize((max(w, int(w * margin_scale)), max(h, int(h * margin_scale))), Image.LANCZOS)
        bw, bh = big.size

        dx = amplitude_px * (
            0.5 * np.sin(2 * np.pi * freqs[0] * t + phases[0]) +
            0.3 * np.sin(2 * np.pi * freqs[1] * t + phases[1]) +
            0.2 * np.sin(2 * np.pi * freqs[2] * t + phases[2])
        )
        dy = amplitude_px * (
            0.5 * np.sin(2 * np.pi * freqs[0] * t + phases[3]) +
            0.3 * np.sin(2 * np.pi * freqs[1] * t + phases[4]) +
            0.2 * np.sin(2 * np.pi * freqs[2] * t + phases[5])
        )
        angle = rotation_deg * np.sin(2 * np.pi * freqs[1] * t * 0.7 + phases[6])

        rotated = big.rotate(angle, resample=Image.BICUBIC, expand=False)
        left = int(round((bw - w) / 2 - dx))
        top = int(round((bh - h) / 2 - dy))
        left = max(0, min(bw - w, left))
        top = max(0, min(bh - h, top))
        cropped = rotated.crop((left, top, left + w, top + h))

        arr = np.array(cropped).astype(np.float32)
        flicker = 1.0 + flicker_strength * np.sin(2 * np.pi * 9.0 * t + phases[0] * 1.3)
        arr = np.clip(arr * flicker, 0, 255).astype(np.uint8)
        return arr

    return clip.transform(transform)


def create_flipbook_cut_clip(image_path, duration, out_size, shot, jitter_px=2.0, seed=0):
    """FLIPBOOK_CROP_SHOTSの1コマ分を切り出し、軽いKen Burns＋紙めくり風の微振動を掛けたクリップを作る"""
    import tempfile
    if shot["w"] >= 0.999 and shot["h"] >= 0.999:
        source = image_path
    else:
        tmp = os.path.join(
            tempfile.gettempdir(), f"_flipbook_{shot['name']}_{os.path.basename(image_path)}"
        )
        source = create_closeup_crop(
            image_path, tmp, width_ratio=shot["w"], height_ratio=shot["h"], center=shot["center"]
        )
    clip = create_ken_burns_clip(source, duration=duration, motion="zoom_in", zoom_ratio=0.05, out_size=out_size)
    return apply_paper_flip_jitter(clip, seed=seed, amplitude_px=jitter_px)


def build_pose_sequence_clip(pose_image_paths, total_duration, out_size, jitter_px=2.0, scene_index=0):
    """
    実際に用意された複数枚のポーズ違い画像を、順番に硬いカットで切り替えて1シーン分のクリップを作る
    （crop_scaleによる見せかけの切り替えではなく、本物のポーズ違いによる「動く」パラパラ漫画）。
    各コマには紙めくり風の微振動（apply_paper_flip_jitter）を加える。
    """
    from moviepy import concatenate_videoclips
    n = len(pose_image_paths)
    cut_dur = max(0.15, total_duration / n)
    sub_clips = []
    for i, path in enumerate(pose_image_paths):
        clip = create_ken_burns_clip(path, duration=cut_dur, motion="zoom_in", zoom_ratio=0.04, out_size=out_size)
        clip = apply_paper_flip_jitter(clip, seed=scene_index * 100 + i, amplitude_px=jitter_px)
        sub_clips.append(clip)
    return concatenate_videoclips(sub_clips, method="compose")


# ==========================================
# 背景分離パラパラ演出（背景はケンバーンズで滑らかに、人物だけコマ落としで動かす）
# rembg（無料・完全ローカルのAI背景除去ライブラリ）で各ポーズ画像から人物だけを自動切り抜き、
# 背景と全く同じカメラワーク（scale/position）を共有させることで、
# 「背景は滑らかに動くのに人物だけカクカク動く」対比のある演出を作る。
# 初回のみ、rembgのモデルファイル（約176MB）が自動ダウンロードされる（以降は完全無料・ローカル）。
# ==========================================

def get_or_create_character_cutout(pose_image_path):
    """
    ポーズ画像から人物だけを切り抜いたRGBA画像を作る（rembgによる自動背景除去）。
    一度作った切り抜きは同じフォルダにキャッシュし、次回以降は再利用する。
    """
    base, _ext = os.path.splitext(pose_image_path)
    cutout_path = f"{base}_cutout.png"
    if os.path.exists(cutout_path):
        return cutout_path
    from rembg import remove
    from PIL import Image
    img = Image.open(pose_image_path)
    result = remove(img)
    result.save(cutout_path)
    return cutout_path


# ==========================================
# 多層パララックス背景（2〜4枚の背景レイヤーを、奥行きに応じて違う速度で動かして重ねる）
# 1枚目（最も奥）はそのまま、2枚目以降はrembgで自動的に背景を透過させ、手前ほど大きく動かす
# ことで、本物の複数レイヤーによる奥行き感（マルチプレーンカメラ的な効果）を作る。
# ==========================================

def build_multilayer_parallax_clip(layer_image_paths, duration, out_size,
                                    motion="zoom_in", base_zoom_ratio=0.15, fps=24,
                                    motion_start_offset=0.0, depth_scales=None):
    """
    奥行きの異なる複数枚（2〜4枚、遠景→近景の順）の画像を重ねて、手前のレイヤーほど
    大きく・速く動かすことで多層パララックス（奥行き感）を作る。
    layer_image_paths[0]（最も奥）はそのまま背景として使い、2枚目以降はrembgで自動的に
    背景を透過させてから、その上に重ねる。
    depth_scales: 各レイヤーのズーム幅の倍率（未指定なら手前ほど大きくなるよう自動生成）。
    """
    from moviepy import CompositeVideoClip

    n = len(layer_image_paths)
    if depth_scales is None:
        # 手前のレイヤーほど大きく動く（1.0, 1.6, 2.3, 3.0 ...）
        depth_scales = [1.0 + 0.65 * i for i in range(n)]

    layer_clips = []
    for i, path in enumerate(layer_image_paths):
        if i == 0:
            source = path  # 最も奥のレイヤーは画面全体の背景としてそのまま使う
        else:
            try:
                source = get_or_create_character_cutout(path)  # 汎用の自動背景除去（人物専用ではない）
            except Exception:
                source = path  # 背景除去に失敗しても、そのレイヤーを使って継続する
        clip = create_ken_burns_clip(
            source, duration=duration, zoom_ratio=base_zoom_ratio * depth_scales[i],
            out_size=out_size, motion=motion, motion_start_offset=motion_start_offset
        )
        layer_clips.append(clip)

    return CompositeVideoClip(layer_clips, size=out_size).with_duration(duration)


def build_layered_stopmotion_clip(background_path, character_pose_paths, duration, out_size,
                                   motion="zoom_in", zoom_ratio=0.15, hold_seconds=0.35, fps=24,
                                   motion_start_offset=0.0, background_layer_paths=None):
    """
    背景はケンバーンズ効果（または多層パララックス）で滑らかに動かしつつ、人物だけをパラパラ漫画風
    （コマ落とし）に見せる合成クリップ。
    background_path: 背景として使うこのシーンの画像（通常はポーズ違いの1枚目。background_layer_paths
                      が2枚以上指定されていればそちらが優先される）
    background_layer_paths: 奥行き用の背景レイヤー（2〜4枚、遠景→近景の順）。指定時は多層パララックス背景を使う
    character_pose_paths: 人物のポーズ違い画像（背景ごと。ここからrembgで人物だけを自動切り抜く）
    hold_seconds: 人物側の1コマを保持する秒数（小さいほどよく動き、大きいほどカクカク感が強い）
    背景と人物に「全く同じカメラの動き」を適用するため、人物のコマが切り替わってもカメラ自体は
    途切れず滑らかにつながる（KEN_BURNSの計算式を両レイヤーで共有）。
    """
    import numpy as np
    from PIL import Image
    from moviepy import VideoClip, CompositeVideoClip

    target_w, target_h = out_size

    # 背景レイヤー：奥行きレイヤーが2枚以上あれば多層パララックス、無ければ通常のKen Burnsクリップ
    if background_layer_paths and len(background_layer_paths) >= 2:
        bg_clip = build_multilayer_parallax_clip(
            background_layer_paths, duration, out_size, motion=motion, base_zoom_ratio=zoom_ratio,
            fps=fps, motion_start_offset=motion_start_offset
        )
    else:
        bg_clip = create_ken_burns_clip(
            background_path, duration=duration, zoom_ratio=zoom_ratio, out_size=out_size,
            motion=motion, motion_start_offset=motion_start_offset
        )

    # 人物レイヤー：各ポーズを自動で背景除去し、背景と同じカメラの動きを共有させる
    cutout_paths = []
    for p in character_pose_paths:
        try:
            cutout_paths.append(get_or_create_character_cutout(p))
        except Exception:
            cutout_paths.append(p)  # 背景除去に失敗した場合は元画像のまま使う（透過なしで劣化するが継続する）

    char_imgs = [Image.open(p).convert("RGBA") for p in cutout_paths]
    img_w, img_h = char_imgs[0].size
    overscan = 1 + zoom_ratio
    base_scale = max(target_w / img_w, target_h / img_h) * overscan
    scaled_w, scaled_h = max(1, int(img_w * base_scale)), max(1, int(img_h * base_scale))
    scaled_imgs = [im.resize((scaled_w, scaled_h), Image.LANCZOS) for im in char_imgs]

    slack_x = max(0, scaled_w - target_w)
    slack_y = max(0, scaled_h - target_h)
    offset = max(0.0, min(motion_start_offset, duration))
    motion_duration = max(duration - offset, 0.001)
    n = len(scaled_imgs)

    def shifted(t):
        return max(0.0, t - offset)

    def scale_at(t):
        st = shifted(t)
        if motion == "zoom_out":
            return 1.0 + (zoom_ratio * 0.5) * (1 - st / motion_duration)
        return 1.0 + (zoom_ratio * 0.5) * (st / motion_duration)

    def offset_at(t):
        progress = min(max(shifted(t) / motion_duration, 0.0), 1.0)
        x = -slack_x * (progress if motion == "pan_right" else (1 - progress) if motion == "pan_left" else 0.5)
        y = -slack_y * (progress if motion == "pan_down" else (1 - progress) if motion == "pan_up" else 0.5)
        return x, y

    def render_char_frame(t):
        pose_idx = min(int(t / hold_seconds), n - 1)
        img = scaled_imgs[pose_idx]
        w, h = img.size
        if motion in ("zoom_in", "zoom_out"):
            extra = scale_at(t)
            if extra != 1.0:
                img = img.resize((max(1, int(w * extra)), max(1, int(h * extra))), Image.LANCZOS)
            paste_x = int(-(img.size[0] - target_w) / 2)
            paste_y = int(-(img.size[1] - target_h) / 2)
        else:
            x, y = offset_at(t)
            paste_x, paste_y = int(x), int(y)
        canvas = Image.new("RGBA", out_size, (0, 0, 0, 0))
        canvas.alpha_composite(img, (paste_x, paste_y))
        return canvas

    def make_frame(t):
        return np.array(render_char_frame(t))[:, :, :3]

    def make_mask_frame(t):
        return np.array(render_char_frame(t))[:, :, 3].astype(np.float64) / 255.0

    char_clip = VideoClip(make_frame, duration=duration).with_fps(fps)
    char_mask = VideoClip(make_mask_frame, duration=duration, is_mask=True).with_fps(fps)
    char_clip = char_clip.with_mask(char_mask)

    return CompositeVideoClip([bg_clip, char_clip], size=out_size).with_duration(duration)


def build_scene_clip(source_image_path, duration, motion, motion_start_offset, out_size, fps,
                      cut_style="duo", effect_type="ken_burns_only", scene_index=0, gimmick=None,
                      flipbook_cut_seconds=0.9, flipbook_jitter_px=2.0, flipbook_crop_scale=1.0):
    """
    1シーン分の映像クリップを、cut_styleに応じて内部で複数カットに割って作る。
    cut_style:
      "off"      : 通常のKen Burns 1カットのみ
      "duo"      : 全景→寄りアップの2カット（軽めのテンポアップ）
      "flipbook" : 約flipbook_cut_seconds秒ごとに硬いカットで切り替わる、パラパラ漫画調の複数カット
                   （各コマに紙めくり風の微振動: flipbook_jitter_px、クロップの寄り具合: flipbook_crop_scale）
    テロップ・ナレーション音声・環境エフェクト・実写ギミックのローリング演出は、
    呼び出し側でこの戻り値のクリップに対して一律に重ねる想定。
    """
    from moviepy import concatenate_videoclips

    excluded = effect_type in MULTICUT_EXCLUDED_EFFECTS

    if cut_style == "flipbook" and not excluded and duration >= max(1.3, flipbook_cut_seconds * 1.4):
        target_cut = max(0.3, flipbook_cut_seconds)
        n_cuts = max(2, min(12, round(duration / target_cut)))
        cut_dur = duration / n_cuts
        shots = get_flipbook_shots(crop_scale=flipbook_crop_scale)
        offset = scene_index % len(shots)
        sub_clips = []
        for i in range(n_cuts):
            shot = shots[(offset + i) % len(shots)]
            try:
                sub_clips.append(create_flipbook_cut_clip(
                    source_image_path, cut_dur, out_size, shot,
                    jitter_px=flipbook_jitter_px, seed=scene_index * 100 + i
                ))
            except Exception:
                sub_clips.append(create_ken_burns_clip(
                    source_image_path, duration=cut_dur, motion="zoom_in", zoom_ratio=0.05, out_size=out_size
                ))
        return concatenate_videoclips(sub_clips, method="compose")

    if cut_style == "duo" and not excluded and not gimmick and duration >= 2.2:
        import tempfile
        wide_dur = max(1.2, duration * 0.62)
        close_dur = max(0.8, duration - wide_dur)
        wide = create_ken_burns_clip(
            source_image_path, duration=wide_dur, motion=motion, out_size=out_size,
            motion_start_offset=min(motion_start_offset, wide_dur * 0.5)
        )
        try:
            tmp_close = os.path.join(tempfile.gettempdir(), f"_duo_close_{os.path.basename(source_image_path)}")
            closeup_source = create_closeup_crop(source_image_path, tmp_close)
            close = create_ken_burns_clip(closeup_source, duration=close_dur, motion="zoom_in", zoom_ratio=0.22, out_size=out_size)
        except Exception:
            close = create_ken_burns_clip(source_image_path, duration=close_dur, motion="zoom_in", zoom_ratio=0.22, out_size=out_size)
        return concatenate_videoclips([wide, close], method="compose")

    # フォールバック（cut_style="off"、対象外の演出、シーンが短すぎる場合など）：通常のKen Burns 1カット
    return create_ken_burns_clip(
        source_image_path, duration=duration, motion=motion, out_size=out_size,
        motion_start_offset=motion_start_offset
    )



def create_ken_burns_clip(image_path, duration=3.0, zoom_ratio=0.15, out_size=(1280, 720), motion="zoom_in",
                           motion_start_offset=0.0):
    """
    1枚の静止画からKen Burns動画クリップを作る。
    motion: "zoom_in" / "zoom_out" / "pan_left" / "pan_right" / "pan_up" / "pan_down" / "punch_zoom"
    punch_zoom: 冒頭の一瞬で顔などに勢いよく寄る「パンチズーム」。緩急を作りたい here-and-there の
                クライマックスシーンでの使用を想定（通常シーンでの多用は非推奨）。
    motion_start_offset: この秒数だけ、画面を静止させてから動きを始める（＝間合い）。
                          ナレーションの語り出しに動きを合わせたい場合に使う。
    """
    from moviepy import ImageClip, CompositeVideoClip

    base = ImageClip(image_path)
    img_w, img_h = base.size
    target_w, target_h = out_size

    # out_sizeを覆う(cover)ように、動きの分だけ余分に拡大しておく
    # punch_zoomは通常のズームより大きく踏み込むため、余白を多めに確保する
    overscan = 1 + (zoom_ratio * 2.2 if motion == "punch_zoom" else zoom_ratio)
    base_scale = max(target_w / img_w, target_h / img_h) * overscan
    base = base.resized(base_scale)
    scaled_w, scaled_h = base.size

    # パン移動に使える余白（画面からはみ出している分）
    slack_x = max(0, scaled_w - target_w)
    slack_y = max(0, scaled_h - target_h)

    # 「間」の分だけ、動きの時間軸を後ろにずらす（オフセット中は t=0 のまま静止する）
    offset = max(0.0, min(motion_start_offset, duration))
    motion_duration = max(duration - offset, 0.001)

    def shifted(t):
        return max(0.0, t - offset)

    if motion == "zoom_out":
        def scale_fn(t):
            return 1.0 + (zoom_ratio * 0.5) * (1 - shifted(t) / motion_duration)
        moving = base.resized(scale_fn).with_position("center")

    elif motion == "punch_zoom":
        punch_point = motion_duration * 0.28  # 語り出しから28%で一気にズームし、残りは寄ったまま話を聞かせる
        max_extra = zoom_ratio * 1.8   # 通常ズームイン(0.5倍)よりかなり大きく踏み込む
        settle_extra = zoom_ratio * 0.15  # パンチ後もごくわずかに寄り続ける

        def scale_fn(t):
            st = shifted(t)
            if punch_point > 0 and st <= punch_point:
                p = st / punch_point
                eased = 1 - (1 - p) ** 3  # ease-out：素早く始まり、すっと収まる
                return 1.0 + max_extra * eased
            remain = max(motion_duration - punch_point, 0.001)
            p2 = (st - punch_point) / remain
            return 1.0 + max_extra + settle_extra * min(p2, 1.0)
        moving = base.resized(scale_fn).with_position("center")

    elif motion in ("pan_left", "pan_right", "pan_up", "pan_down"):
        def pos_fn(t):
            progress = min(max(shifted(t) / motion_duration, 0.0), 1.0)
            if motion == "pan_right":
                x = -slack_x * progress
            elif motion == "pan_left":
                x = -slack_x * (1 - progress)
            else:
                x = -slack_x / 2
            if motion == "pan_down":
                y = -slack_y * progress
            elif motion == "pan_up":
                y = -slack_y * (1 - progress)
            else:
                y = -slack_y / 2
            return (x, y)
        moving = base.with_position(pos_fn)

    else:  # "zoom_in"（デフォルト）
        def scale_fn(t):
            return 1.0 + (zoom_ratio * 0.5) * (shifted(t) / motion_duration)
        moving = base.resized(scale_fn).with_position("center")

    moving = moving.with_duration(duration)
    canvas = CompositeVideoClip([moving], size=out_size).with_duration(duration)
    return canvas


# Ken Burnsの動きにバリエーションを持たせるための巡回パターン
# （同じズームインの繰り返しにならないよう、シーンごとに順番に切り替える）
KEN_BURNS_MOTION_CYCLE = ["zoom_in", "pan_right", "zoom_out", "pan_left"]


def pick_ken_burns_motion(index):
    """シーンの通し番号（0始まり）から、決定的にKen Burnsの動きを選ぶ"""
    return KEN_BURNS_MOTION_CYCLE[index % len(KEN_BURNS_MOTION_CYCLE)]


# ==========================================
# テロップ（強調字幕バナー）関連
# ==========================================

# 和文フォントの候補（macOS標準搭載のヒラギノを優先。見つからない場合は他を順に試す）
_TELOP_FONT_CANDIDATES = [
    "/System/Library/Fonts/ヒラギノ明朝 ProN.ttc",
    "/System/Library/Fonts/Hiragino Mincho ProN.ttc",
    "/System/Library/Fonts/ヒラギノ角ゴシック W6.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/Library/Fonts/Noto Serif CJK JP Bold.otf",
    # 検証環境（Linux）用フォールバック
    "/usr/share/fonts/opentype/noto/NotoSerifCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
]


def get_telop_font(size=48):
    """テロップ用の和文フォントを探して読み込む。見つからなければPILのデフォルトにフォールバックする"""
    from PIL import ImageFont
    for path in _TELOP_FONT_CANDIDATES:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                continue
    return ImageFont.load_default()


def create_telop_clip(text, duration, out_size=(1280, 720), font_size=48, position="bottom", margin=40):
    """
    昔話風の味わいを出す和文フォントで、強調テロップ（半透明バナー＋テキスト）のクリップを作る。
    Ken Burnsクリップの上に重ねて使う（add_telop_overlay参照）。
    position: "bottom" または "top"
    """
    import numpy as np
    from PIL import Image, ImageDraw
    from moviepy import ImageClip

    font = get_telop_font(font_size)
    target_w, target_h = out_size

    dummy = Image.new("RGBA", (10, 10))
    d0 = ImageDraw.Draw(dummy)
    max_text_w = target_w - margin * 2

    # 画面幅に収まるよう、1文字ずつ足しながら折り返す（日本語は単語区切りが無いため）
    lines = []
    current = ""
    for ch in text:
        test = current + ch
        bbox = d0.textbbox((0, 0), test, font=font)
        if bbox[2] - bbox[0] > max_text_w and current:
            lines.append(current)
            current = ch
        else:
            current = test
    if current:
        lines.append(current)

    line_height = int(font_size * 1.5)
    banner_h = line_height * len(lines) + margin

    canvas = Image.new("RGBA", out_size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)

    banner_top = (target_h - banner_h) if position == "bottom" else 0
    draw.rectangle([0, banner_top, target_w, banner_top + banner_h], fill=(20, 16, 12, 165))

    y = banner_top + margin // 2
    for line in lines:
        bbox = draw.textbbox((0, 0), line, font=font)
        line_w = bbox[2] - bbox[0]
        x = (target_w - line_w) / 2
        draw.text((x, y), line, font=font, fill=(250, 240, 222, 255))
        y += line_height

    return ImageClip(np.array(canvas)).with_duration(duration)


def add_telop_overlay(base_clip, text, out_size=(1280, 720), font_size=48, position="bottom"):
    """Ken Burnsクリップ(base_clip)の上に、テロップを重ねたクリップを返す"""
    from moviepy import CompositeVideoClip
    telop = create_telop_clip(
        text, base_clip.duration, out_size=out_size, font_size=font_size, position=position
    )
    return CompositeVideoClip([base_clip, telop], size=out_size).with_duration(base_clip.duration)


def add_crossfade_transitions(clips, transition_duration=0.6):
    """
    クリップ間にクロスフェード（ディゾルブ）を挟んで1本に連結する。
    moviepy標準の「負のpadding + CrossFadeIn」パターンを使用。
    """
    from moviepy import concatenate_videoclips
    from moviepy.video.fx import CrossFadeIn

    if len(clips) <= 1:
        return concatenate_videoclips(clips, method="compose") if clips else None

    faded = [clips[0]]
    for c in clips[1:]:
        faded.append(c.with_effects([CrossFadeIn(transition_duration)]))

    return concatenate_videoclips(faded, method="compose", padding=-transition_duration)


def add_fade_through_black_transitions(clips, fade_duration=0.4):
    """
    各カットの前後を黒でフェードイン・フェードアウトさせてから連結する（ディップ・トゥ・ブラック）。
    """
    from moviepy import concatenate_videoclips
    from moviepy.video.fx import FadeIn, FadeOut

    n = len(clips)
    processed = []
    for i, c in enumerate(clips):
        effects = []
        if i > 0:
            effects.append(FadeIn(fade_duration))
        if i < n - 1:
            effects.append(FadeOut(fade_duration))
        processed.append(c.with_effects(effects) if effects else c)

    return concatenate_videoclips(processed, method="compose")


# ナレーション音声まわりの共通定数（シーン尺の計算・実際の音声配置の両方で使う）
NARRATION_LEAD_IN = 0.3   # シーン開始から、ナレーション再生を始めるまでの間（秒）
NARRATION_LEAD_OUT = 0.5  # ナレーション終了後、シーンが切り替わるまでの余白（秒）


def get_audio_duration(path):
    """ナレーション音声ファイルの長さ（秒）を取得する"""
    from moviepy import AudioFileClip
    with AudioFileClip(path) as ac:
        return ac.duration


def detect_speech_segments(audio_path, silence_thresh_db=-40, min_silence_duration=0.3, analysis_fps=44100):
    """
    ナレーション音声から、無音区間で区切られた「発話区間（間合い）」を検出する。
    ffmpegで直接PCMデコードして解析する（MoviePyのAudioFileClipは、音声の長さが
    ちょうど区切りの良い秒数のときに末尾フレームでエラーになることがあるため使わない）。
    戻り値：[(start_sec, end_sec), ...] という発話区間のリスト（音量ベースの簡易検出）。
    """
    import subprocess
    import numpy as np

    cmd = [
        "ffmpeg", "-v", "error", "-i", audio_path,
        "-f", "s16le", "-acodec", "pcm_s16le",
        "-ac", "1", "-ar", str(analysis_fps),
        "-",
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, check=True)
        raw = result.stdout
    except Exception:
        return []

    if not raw:
        return []

    arr = np.frombuffer(raw, dtype=np.int16).astype(np.float64) / 32768.0

    window = max(1, int(0.05 * analysis_fps))  # 50ms窓でRMS(音量)を計算
    n_windows = len(arr) // window
    if n_windows == 0:
        return []

    rms = np.array([
        np.sqrt(np.mean(arr[i * window:(i + 1) * window].astype(np.float64) ** 2) + 1e-12)
        for i in range(n_windows)
    ])
    db = 20 * np.log10(rms + 1e-12)
    is_silent = db < silence_thresh_db

    segments = []
    start = None
    silence_run = 0.0
    win_sec = window / analysis_fps
    for i, silent in enumerate(is_silent):
        t = i * win_sec
        if not silent:
            if start is None:
                start = t
            silence_run = 0.0
        else:
            if start is not None:
                silence_run += win_sec
                if silence_run >= min_silence_duration:
                    segments.append((start, t - silence_run))
                    start = None
                    silence_run = 0.0
    if start is not None:
        segments.append((start, n_windows * win_sec))

    return segments


def compute_narration_timing(scene_id, narration_dir, default_duration=3.0,
                              lead_in=NARRATION_LEAD_IN, lead_out=NARRATION_LEAD_OUT, min_duration=2.0,
                              silence_thresh_db=-40, min_silence_duration=0.3):
    """
    ナレーション音声から、シーンの「表示時間」と「動き出しまでの間（motion_start_offset）」を
    まとめて計算する。
    - 表示時間：音声の長さ＋前後の余白
    - motion_start_offset：音声内で最初に声が始まる時刻（＝そこまでは画を静止させ、
      語り出しと同時にKen Burnsの動きを始める）
    見つからない・解析できない場合は (default_duration, 0.0) を返す。
    """
    if not narration_dir:
        return default_duration, 0.0

    for ext in (".wav", ".mp3"):
        candidate = os.path.join(narration_dir, f"{scene_id}{ext}")
        if os.path.exists(candidate):
            try:
                audio_duration = get_audio_duration(candidate)
                duration = max(min_duration, audio_duration + lead_in + lead_out)
                segments = detect_speech_segments(
                    candidate, silence_thresh_db=silence_thresh_db,
                    min_silence_duration=min_silence_duration
                )
                motion_start_offset = (segments[0][0] + lead_in) if segments else lead_in
                motion_start_offset = min(motion_start_offset, duration * 0.6)  # 間を取りすぎないよう上限を設ける
                return duration, motion_start_offset
            except Exception:
                break

    return default_duration, 0.0


def find_narration_audio_path(scene_id, narration_dir):
    """指定シーンに対応するナレーション音声ファイル（.wav優先→.mp3）のパスを探す"""
    if not narration_dir:
        return None
    for ext in (".wav", ".mp3"):
        candidate = os.path.join(narration_dir, f"{scene_id}{ext}")
        if os.path.exists(candidate):
            return candidate
    return None


def assemble_video(scenes, output_path, scene_duration=3.0, fps=24, progress_callback=None,
                    transition="crossfade", transition_duration=0.6,
                    vary_motion=True, narration_dir=None, out_size=(1280, 720),
                    cut_style="duo", flipbook_cut_seconds=0.9, flipbook_jitter_px=2.0,
                    flipbook_crop_scale=1.0, layered_stopmotion=False, layered_hold_seconds=0.35,
                    respect_motion_plan=True):
    """
    シーンの画像(image_path)を順番にKen Burnsで動画化し、1本のMP4に連結する。
    transition: "crossfade" / "fade_black" / "none"（シーンとシーンの間のつなぎ方）
    vary_motion: Trueならシーンごとにズームイン/ズームアウト/パンを巡回させる
    narration_dir: 指定すると、{scene_id}.wav / .mp3 を読み込んで
                    (1) その長さに合わせて各シーンの表示時間を自動計算し、
                    (2) 実際にそのシーンの音声として動画に合体させる（NARRATION_LEAD_IN秒だけ待ってから再生開始）。
    cut_style: 1シーンの中身をどう割るか（build_scene_clip()参照）
      "off"      : 通常のKen Burns 1カットのみ
      "duo"      : 全景→寄りアップの2カット（軽めのテンポアップ）
      "flipbook" : flipbook_cut_seconds秒ごとに硬いカットで切り替わる、パラパラ漫画調の高速マルチカット
      いずれもシーンとシーンの間のつなぎ方(transition)には影響しない
      （シーン内部は常に硬いカット、シーン間だけtransitionが適用される）。
    flipbook_cut_seconds: cut_style="flipbook"時の1コマあたりの秒数（コマ切り替え速度）
    flipbook_jitter_px:   cut_style="flipbook"時の紙めくり風の微振動の強さ（px、0で無効）
    flipbook_crop_scale:  cut_style="flipbook"時のクロップ倍率（1.0=既定、小さいほど強く寄る）
    layered_stopmotion:   Trueかつ実際のポーズ画像が2枚以上あるシーンで、背景はKen Burnsで滑らかに、
                           人物だけをコマ落とし（パラパラ漫画風）に見せる合成を使う
                           （rembgによる自動背景除去。初回のみモデルファイルのダウンロードが発生する）
    layered_hold_seconds: layered_stopmotion時、人物側の1コマを保持する秒数（小さいほどよく動く）
    respect_motion_plan:  Trueの場合、scene["motion_plan"]（旧版のシーン分析で決めた演出プラン）が
                           あれば、そのシーンだけ layered_stopmotion を上書きする
                           （例：全体はTrueでも、そのシーンのmotion_planがFalseなら通常の背景を使う）

    scene["effect_type"] が particle_overlay / water_ripple_bleed / lighting_flicker のいずれかの場合、
    花びら・光の粒・水面のゆらめき・木漏れ日などの環境エフェクトを自動で重ねる
    （apply_environmental_overlay()、PIL+numpy+moviepyのみ・コスト0円）。

    scene に "gimmick_item" が設定されている場合、1話に1回だけの実写コラージュ演出を適用する:
      gimmick_item = {
          "image_path": "items/kaki_real.png",  # 背景透過PNG推奨
          "mode": "composite" または "flash",
          "position": (0.5, 0.5),   # composite時：画像に対する相対位置(0〜1)
          "scale": 0.3,             # composite時：背景横幅に対するアイテムの幅比率
          "flash_duration": 0.5,    # flash時：全画面表示する秒数
      }
    scene に "camera_motion" があれば、そのシーンだけ巡回パターンを無視して指定の動き
    （例："punch_zoom"）を使う。scene に "telop_text" があれば、強調テロップを重ねる。
    progress_callback(done, total) を各シーン処理後に呼び出す。
    """
    import tempfile

    ordered = sorted(scenes, key=lambda s: s["scene_id"])
    clips = []
    total = len(ordered)
    has_any_audio = False

    for i, scene in enumerate(ordered):
        image_path = scene.get("image_path")
        if not image_path or not os.path.exists(image_path):
            continue

        duration, motion_start_offset = compute_narration_timing(
            scene["scene_id"], narration_dir=narration_dir, default_duration=scene_duration
        )
        motion = scene.get("camera_motion") or (pick_ken_burns_motion(i) if vary_motion else "zoom_in")
        effect_type = scene.get("effect_type", "ken_burns_only")
        effect_reason = scene.get("effect_reason", "")

        gimmick = scene.get("gimmick_item")
        source_image_path = image_path

        # 実写アイテムの「画面内合成」：Ken Burnsをかける前の静止画に実写を合成する
        # （合成後の画像がそのままflipbook/duoの各カットの元になるので、実写もどのコマにも自然に映り込む）
        if gimmick and gimmick.get("image_path") and os.path.exists(gimmick["image_path"]) \
                and gimmick.get("mode", "composite") == "composite":
            tmp_out = os.path.join(
                tempfile.gettempdir(), f"{scene['scene_id']}_gimmick.png"
            )
            try:
                source_image_path = composite_gimmick_item(
                    image_path, gimmick["image_path"], tmp_out,
                    position=tuple(gimmick.get("position", (0.5, 0.5))),
                    scale=gimmick.get("scale", 0.3),
                )
            except Exception:
                source_image_path = image_path  # 合成に失敗しても元画像で継続する

        # このシーンの映像クリップ本体
        # 実際に用意された複数ポーズの画像（pose_image_paths）が2枚以上あれば、本物のポーズ違いで動かす。
        # layered_stopmotion=True なら、さらに背景と人物を分離し「背景は滑らか・人物はコマ落とし」にする。
        # layer_image_paths（背景レイヤー）が2枚以上あれば、背景そのものも多層パララックスにする。
        # 無ければ従来通り cut_style に従って内部カットを割る。
        pose_image_paths = scene.get("pose_image_paths") or []
        layer_image_paths = scene.get("layer_image_paths") or []

        motion_plan = scene.get("motion_plan") if respect_motion_plan else None
        use_layered_for_scene = (
            motion_plan.get("layered_stopmotion", layered_stopmotion) if motion_plan else layered_stopmotion
        )

        if len(pose_image_paths) >= 2 and effect_type not in MULTICUT_EXCLUDED_EFFECTS:
            if use_layered_for_scene:
                try:
                    clip = build_layered_stopmotion_clip(
                        pose_image_paths[0], pose_image_paths, duration, out_size,
                        motion=motion, hold_seconds=layered_hold_seconds, fps=fps,
                        motion_start_offset=motion_start_offset, background_layer_paths=layer_image_paths
                    )
                except Exception:
                    # 背景分離に失敗しても（rembg未導入等）、通常のポーズ切り替えで動画自体は継続する
                    clip = build_pose_sequence_clip(
                        pose_image_paths, duration, out_size, jitter_px=flipbook_jitter_px, scene_index=i
                    )
            else:
                clip = build_pose_sequence_clip(
                    pose_image_paths, duration, out_size, jitter_px=flipbook_jitter_px, scene_index=i
                )
        elif len(layer_image_paths) >= 2 and effect_type not in MULTICUT_EXCLUDED_EFFECTS:
            # 人物のポーズ違いは無いが、背景レイヤーだけは用意されているシーン
            try:
                clip = build_multilayer_parallax_clip(
                    layer_image_paths, duration, out_size, motion=motion, fps=fps,
                    motion_start_offset=motion_start_offset
                )
            except Exception:
                clip = build_scene_clip(
                    source_image_path, duration, motion, motion_start_offset, out_size, fps,
                    cut_style=cut_style, effect_type=effect_type, scene_index=i, gimmick=gimmick,
                    flipbook_cut_seconds=flipbook_cut_seconds, flipbook_jitter_px=flipbook_jitter_px,
                    flipbook_crop_scale=flipbook_crop_scale
                )
        else:
            clip = build_scene_clip(
                source_image_path, duration, motion, motion_start_offset, out_size, fps,
                cut_style=cut_style, effect_type=effect_type, scene_index=i, gimmick=gimmick,
                flipbook_cut_seconds=flipbook_cut_seconds, flipbook_jitter_px=flipbook_jitter_px,
                flipbook_crop_scale=flipbook_crop_scale
            )

        # 環境エフェクト（花びら・光の粒・水面のゆらめき・木漏れ日）はシーン全体に重ねる
        clip = apply_environmental_overlay(
            clip, effect_type, effect_reason, duration, out_size, fps, scene["scene_id"]
        )

        # 実写アイテムの「ローリング」：シーンの映像の上に、転がって通過するアイテムを重ねる
        if gimmick and gimmick.get("image_path") and os.path.exists(gimmick["image_path"]) \
                and gimmick.get("mode") == "rolling":
            try:
                from moviepy import CompositeVideoClip
                rolling_overlay = create_gimmick_rolling_overlay(
                    gimmick["image_path"], duration=duration, out_size=out_size,
                    direction=gimmick.get("direction", "right_to_left"),
                    y_position=gimmick.get("position", (0.5, 0.78))[1],
                    fps=fps,
                )
                clip = CompositeVideoClip([clip, rolling_overlay], size=out_size).with_duration(duration)
            except Exception:
                pass  # ローリング演出に失敗しても動画自体は継続する

        telop_text = scene.get("telop_text")
        if telop_text:
            try:
                clip = add_telop_overlay(clip, telop_text, out_size=out_size)
            except Exception:
                pass  # テロップ描画に失敗しても動画自体は継続する

        # ナレーション音声をこのシーンのクリップに合体させる（あれば。内部が複数カットでも通しで1本再生）
        narration_path = find_narration_audio_path(scene["scene_id"], narration_dir)
        if narration_path:
            try:
                from moviepy import AudioFileClip
                narration_audio = AudioFileClip(narration_path).with_start(NARRATION_LEAD_IN)
                clip = clip.with_audio(narration_audio)
                has_any_audio = True
            except Exception:
                pass  # 音声の合体に失敗しても映像自体は継続する

        clips.append(clip)

        # 実写アイテムの「フラッシュ挿入」：このシーンの直後に一瞬だけ全画面で差し込む
        if gimmick and gimmick.get("image_path") and os.path.exists(gimmick["image_path"]) \
                and gimmick.get("mode") == "flash":
            flash_clip = create_gimmick_flash_clip(
                gimmick["image_path"],
                duration=gimmick.get("flash_duration", 0.5),
                out_size=out_size,
                fps=fps,
            )
            clips.append(flash_clip)

        if progress_callback:
            progress_callback(i + 1, total)

    if not clips:
        raise RuntimeError("動画化できる画像が1枚もありませんでした。先に画像を確認してください。")

    if transition == "crossfade":
        final = add_crossfade_transitions(clips, transition_duration=transition_duration)
    elif transition == "fade_black":
        final = add_fade_through_black_transitions(clips, fade_duration=transition_duration)
    else:
        from moviepy import concatenate_videoclips
        final = concatenate_videoclips(clips, method="compose")

    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    final.write_videofile(
        output_path,
        fps=fps,
        codec="libx264",
        audio=has_any_audio and final.audio is not None,
        audio_codec="aac" if (has_any_audio and final.audio is not None) else None,
        preset="medium",
        logger=None,
    )
    return output_path

# 許可された演出タイプ一覧（ホワイトリスト。これ以外が来たら ken_burns_only に置換）
VALID_EFFECT_TYPES = {
    "ken_burns_only",
    "god_rays", "particle_overlay", "water_ripple_bleed",
    "speed_lines_shake", "squash_stretch", "symbol_overlay", "freeze_stamp",
    "tear_ripple", "saturation_drop_vignette", "rain_cinemagraph", "slow_fadeout",
    "ink_bleed_transition", "cinemagraph_partial", "washi_aging",
    "frame_break_2_5d", "lighting_flicker",
}


# ==========================================
# シーン分析：Web版 Claude とのコピペ方式
# アプリが指示文を作ってコピー → 本人が claude.ai に貼って送信 →
# 答えをコピーしてアプリに貼ると、シーン一覧として取り込まれる。
# ==========================================

# 本編で使う演出（新方針：ふわっとした動き）。これ以外が来たら ken_burns_only に置き換える
MAIN_EFFECT_TYPES = [
    ("ken_burns_only", "slow zoom or pan only (default; use when unsure)"),
    ("god_rays", "soft shafts of light (sacred, divine, underwater light)"),
    ("particle_overlay", "drifting light motes, petals, fireflies"),
    ("water_ripple_bleed", "watercolor wet-bleed / shimmering water"),
    ("tear_ripple", "a tear-like ripple spreading (farewell, realization of loss)"),
    ("saturation_drop_vignette", "colors drain and edges darken (despair, loneliness)"),
    ("rain_cinemagraph", "quiet falling rain or drops (still sorrow)"),
    ("slow_fadeout", "slow 3-4 second fade to dark (final farewell, closing)"),
    ("ink_bleed_transition", "the picture blooms out of watercolor ink (opening, scene change)"),
    ("lighting_flicker", "flickering candle, moonlight or lantern light (also eerie scenes)"),
    ("cinemagraph_partial", "only one part moves: river, smoke, fire, mist"),
    ("washi_aging", "faded washi-paper look (memories, old legends)"),
]
MAIN_EFFECT_NAMES = [name for name, _ in MAIN_EFFECT_TYPES]

# 雰囲気（ナレーションの読み分けにもそのまま使う）
MOOD_TYPES = ["calm", "joyful", "sad", "scary"]
MOOD_LABELS_JA = {"calm": "穏やか", "joyful": "楽しい", "sad": "切ない", "scary": "怖い"}

GIMMICK_MODES = ("composite", "rolling", "flash")

# 区切り語（普通の文章に出てこない専用の言葉。その行に単独で書かれた物だけを目印と判定する）
MARK_SCENE     = "@@SCENE@@"
MARK_SCENE_END = "@@SCENE_END@@"
MARK_ALL_DONE  = "@@ALL_SCENES_DONE@@"

_FIELD_KEYS = ["ID", "NARRATION", "IMAGE", "EFFECT", "MOOD", "LIGHT", "COMPOSITION", "COLOR",
               "LINGER", "GIMMICK"]
_FIELD_RE = re.compile(r"^\**\s*(" + "|".join(_FIELD_KEYS) + r")\s*\**\s*[:：]\s*(.*)$", re.IGNORECASE)
_NONE_WORDS = {"none", "n/a", "na", "null", "nil", "-", "なし", "無し"}

# 本編の絵に文字・吹き出しが紛れ込んでいないかの保険
_TEXT_HINT_PATTERN = re.compile(
    r"speech bubble|text saying|written|caption|\bsaying\s*['\"「]|\blogo\b|\btitle text\b", re.IGNORECASE
)
# 案内役（Turtle Bro）が本編の絵に紛れ込んでいないかの保険（旧名も残す。浦島太郎の亀など普通の亀は対象外）
_HOST_PATTERN = re.compile(r"turtle[\s\-]?bro|kame[\s\-]?oyaji|亀兄さん|亀親父", re.IGNORECASE)


def build_claude_analysis_prompt(story_text, target_scenes=45, extra_instructions=None):
    """Web版 Claude に貼り付けるシーン分析の指示文（英語）を作る"""
    effect_lines = "\n".join(f"- {name}: {desc}" for name, desc in MAIN_EFFECT_TYPES)
    extra = ""
    if extra_instructions:
        extra = (
            "\n## Extra rules from the director (written in Japanese; follow them where they do not "
            "conflict with the format)\n" + extra_instructions.strip() + "\n"
        )
    return f"""You are the director of a YouTube animation series that retells Japanese folktales for adult viewers around the world.
Each episode is about 12 minutes long. The pictures are hand-painted Japanese watercolors that move slowly and dreamily (slow zooms, pans, soft light).
The highest goal: the video itself should feel like a work of art, and viewers should be moved. Every picture must stand on its own as a complete watercolor painting, not a mere illustration.

## Who speaks
- The characters in the story never speak on screen. A friendly sea turtle narrator called "Turtle Bro" tells the whole story in English.
- Turtle Bro is the narrator only. Never put Turtle Bro (or any narrator turtle) in the IMAGE of a story scene.
- Tone for adults: scary scenes must be genuinely scary through atmosphere (darkness, fog, flickering light, silence) - never blood or gore. Humor comes from the narrator's dry, witty remarks, not slapstick.

## Your task
Split the story below into about {int(target_scenes)} scenes (adjust to the story's length; 40 to 50 is typical) and describe each scene in the exact format below.

## Output format (follow exactly)
For every scene, write these lines. Write each marker line alone on its own line, exactly as shown.

{MARK_SCENE}
ID: (scene number, starting at 1, no gaps)
NARRATION: (English narration Turtle Bro reads for this scene, 1-3 sentences, natural spoken English)
IMAGE: (English description of the watercolor painting: characters, action, setting, time of day. No text, letters, speech bubbles, signs or logos. No narrator turtle.)
EFFECT: (exactly one name from the effect list)
MOOD: (exactly one of: calm, joyful, sad, scary)
LIGHT: (the single main light of this scene, e.g. "moonlight through mist", "morning sun through leaves", "flickering lantern")
COMPOSITION: (what is shown large, and what space is left empty - use of empty space)
COLOR: (the role of this scene's colors within the episode's color journey; keep the palette to a few colors)
LINGER: (seconds of silence after the narration where only the picture is shown: 0 for most scenes, 2-4 for beautiful or sad moments, 5-6 for the last scene)
GIMMICK: (None for almost every scene - see the rule below)
{MARK_SCENE_END}

After the very last scene, write this line alone:
{MARK_ALL_DONE}

## Rules
1. Optional values: if there is nothing to write, always write None. Never leave a line out.
2. EFFECT must be one of these names (write the name only). Use ken_burns_only for most scenes; use the others only where the feeling clearly matches.
{effect_lines}
3. MOOD decides how the narration is read, so choose carefully: calm = normal pace, joyful = a little faster, sad = slower with longer pauses, scary = slowest, low and echoing.
4. GIMMICK: in the whole episode choose at most ONE scene where showing a real photograph of an object for one cut would be most surreal and memorable. Write it as: mode | object to photograph | reason. mode is one of composite (an object a character holds or touches), rolling (something round that rolls or falls), flash (an unexpected object appears for a split second). Every other scene: GIMMICK: None.
5. Do not invent scenes that are not in the story. Do not add an intro or outro for Turtle Bro; those are made separately.
6. Write everything except the marker lines in English. Do not use Markdown, bullet points or code blocks.
7. If the answer becomes too long, stop after a complete scene ({MARK_SCENE_END}) without writing {MARK_ALL_DONE}. When I say "continue", go on from the next scene number in the same format.
{extra}
## Story
{story_text.strip()}
"""


def _normalize_marker_line(line):
    """全角で書かれた区切り語も半角に直して判定できるようにする"""
    s = unicodedata.normalize("NFKC", line).strip()
    s = s.strip("`*_ ")
    return s.upper()


def _clean_value(v):
    v = (v or "").strip().strip("*").strip()
    if v.lower() in _NONE_WORDS:
        return None
    return v


def parse_claude_scene_response(text):
    """
    Claude の答えを読み、シーン一覧に変換する。
    戻り値: (scenes, problems, all_done)
      scenes   : シーンの辞書のリスト（ID順）
      problems : 取り込み時に見つかった問題（日本語の文のリスト）
      all_done : 最後の目印（@@ALL_SCENES_DONE@@）があったか
    """
    scenes = []
    problems = []
    all_done = False
    current = None
    last_key = None

    for raw_line in (text or "").splitlines():
        marker = _normalize_marker_line(raw_line)
        if marker == MARK_SCENE:
            if current is not None:
                scenes.append(current)
            current = {}
            last_key = None
            continue
        if marker == MARK_SCENE_END:
            if current is not None:
                scenes.append(current)
            current = None
            last_key = None
            continue
        if marker == MARK_ALL_DONE:
            all_done = True
            continue
        if current is None:
            continue

        norm = unicodedata.normalize("NFKC", raw_line).strip()
        m = _FIELD_RE.match(norm)
        if m:
            last_key = m.group(1).upper()
            current[last_key] = m.group(2).strip()
        elif last_key in ("NARRATION", "IMAGE", "COMPOSITION", "COLOR", "LIGHT") and norm:
            # 長い文が改行されて続いている場合はつなげる
            current[last_key] = (current.get(last_key, "") + " " + norm).strip()

    if current:
        # 最後の SCENE_END が無いまま終わった（答えが途中で切れた）
        problems.append("最後のシーンが途中で切れていたため、取り込みませんでした（続きの答えに含まれていれば大丈夫です）。")

    result = []
    seen_ids = set()
    for item in scenes:
        raw_id = unicodedata.normalize("NFKC", item.get("ID", "") or "")
        id_match = re.search(r"\d+", raw_id)
        if not id_match:
            problems.append("ID（シーン番号）が無いシーンがあったため、取り込みませんでした。")
            continue
        sid = int(id_match.group(0))
        if sid in seen_ids:
            problems.append(f"シーン{sid}が2回出てきたため、後の方を使いました。")
            result = [s for s in result if s["scene_id"] != sid]
        seen_ids.add(sid)

        image = _clean_value(item.get("IMAGE")) or ""
        narration = _clean_value(item.get("NARRATION")) or ""
        if not image:
            problems.append(f"シーン{sid}：絵の説明（IMAGE）がありません。")
        if not narration:
            problems.append(f"シーン{sid}：ナレーション（NARRATION）がありません。")

        effect = (_clean_value(item.get("EFFECT")) or "ken_burns_only").strip().lower()
        effect = re.sub(r"[^a-z0-9_]", "", effect)
        if effect not in MAIN_EFFECT_NAMES:
            problems.append(f"シーン{sid}：演出名「{effect}」は使えないため、ken_burns_only にしました。")
            effect = "ken_burns_only"

        mood = (_clean_value(item.get("MOOD")) or "calm").strip().lower()
        if mood not in MOOD_TYPES:
            problems.append(f"シーン{sid}：雰囲気「{mood}」は使えないため、calm（穏やか）にしました。")
            mood = "calm"

        linger_raw = _clean_value(item.get("LINGER")) or "0"
        lm = re.search(r"\d+(\.\d+)?", linger_raw)
        linger = float(lm.group(0)) if lm else 0.0
        linger = max(0.0, min(10.0, linger))

        gimmick = None
        g = _clean_value(item.get("GIMMICK"))
        if g:
            parts = [p.strip() for p in g.split("|")]
            mode = parts[0].lower() if parts else ""
            if mode in GIMMICK_MODES:
                gimmick = {
                    "mode": mode,
                    "item_hint": parts[1] if len(parts) > 1 else "",
                    "reason": parts[2] if len(parts) > 2 else "",
                }
            else:
                problems.append(f"シーン{sid}：実写ギミックの書き方が読めなかったため、無視しました。")

        result.append({
            "scene_id": sid,
            "narration": narration,
            "image_prompt": image,
            "effect_type": effect,
            "effect_reason": "",
            "mood": mood,
            "light": _clean_value(item.get("LIGHT")) or "",
            "composition": _clean_value(item.get("COMPOSITION")) or "",
            "color_plan": _clean_value(item.get("COLOR")) or "",
            "linger_seconds": linger,
            "gimmick_suggestion": gimmick,
            "status": "pending",
            "needs_review_text_hint": bool(_TEXT_HINT_PATTERN.search(image)),
            "needs_review_turtle_host": bool(_HOST_PATTERN.search(image)),
        })

    result.sort(key=lambda s: s["scene_id"])
    return result, problems, all_done


def merge_scene_lists(existing, new):
    """続きの答えを取り込むとき、シーン番号で合わせて1つにまとめる（同じ番号は新しい方を使う）"""
    by_id = {s["scene_id"]: s for s in (existing or [])}
    for s in new:
        old = by_id.get(s["scene_id"])
        if old and old.get("image_path"):
            s["image_path"] = old["image_path"]
        by_id[s["scene_id"]] = s
    return [by_id[k] for k in sorted(by_id)]


def finalize_scene_list(scenes):
    """取り込み完了時の後処理（番号の抜け・ギミックの数・文字や案内役の混入の確認）"""
    problems = []
    if not scenes:
        return problems
    ids = [s["scene_id"] for s in scenes]
    missing = sorted(set(range(1, max(ids) + 1)) - set(ids))
    if missing:
        problems.append(f"抜けているシーン番号があります：{missing}")
    gimmick_seen = False
    for s in scenes:
        if s.get("gimmick_suggestion"):
            if gimmick_seen:
                s["gimmick_suggestion"] = None
                problems.append(f"実写ギミックは1話に1つまでのため、シーン{s['scene_id']}の提案は外しました。")
            gimmick_seen = True
    text_ids = [s["scene_id"] for s in scenes if s.get("needs_review_text_hint")]
    host_ids = [s["scene_id"] for s in scenes if s.get("needs_review_turtle_host")]
    if text_ids:
        problems.append(f"絵に文字・吹き出しが入りそうなシーン：{text_ids}（IMAGEを確認してください）")
    if host_ids:
        problems.append(f"絵に Turtle Bro が入りそうなシーン：{host_ids}（IMAGEを確認してください）")
    return problems


def build_image_prompt(scene):
    """画像生成ツールに貼る1シーン分のプロンプト（場面＋光＋構図＋色＋固定の画風）"""
    parts = [scene.get("image_prompt", "").strip().rstrip(".")]
    if scene.get("light"):
        parts.append(f"Main light: {scene['light'].strip().rstrip('.')}")
    if scene.get("composition"):
        parts.append(f"Composition: {scene['composition'].strip().rstrip('.')}")
    if scene.get("color_plan"):
        parts.append(f"Color: {scene['color_plan'].strip().rstrip('.')}")
    body = ". ".join(p for p in parts if p)
    return f"{body}. {FIXED_STYLE_SUFFIX}"


def write_narration_txt(scenes, path, title):
    """ナレーション原稿（英語）を書き出す。第4段階で Kokoro の読み上げに使う"""
    lines = [f"{title} - narration script (Turtle Bro)", "=" * 60, ""]
    for s in scenes:
        mood = s.get("mood", "calm")
        lines.append(f"[Scene {s['scene_id']}] mood: {mood} / linger: {s.get('linger_seconds', 0)}s")
        lines.append(s.get("narration", ""))
        lines.append("")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return path



# 固定スタイルプロンプト（全シーン共通で付与し、絵柄のブレを抑える）
FIXED_STYLE_SUFFIX = (
    "hand-painted Japanese watercolor painting, soft natural light, dappled sunlight through leaves, "
    "translucent sky, carefully detailed grass and plants, characters drawn with simple clear lines, "
    "nostalgic Japanese countryside atmosphere, warm colors, visible pigment granulation and watercolor "
    "bleeding, cold-press paper texture, no text, no letters, no logos, no speech bubbles"
)

# ==========================================
# Turtle Bro（全話共通の語り手）関連
# 内部のファイル名・関数名は旧名（kame_oyaji）のまま。画面の表示名だけ Turtle Bro に変えている
# ==========================================

# Turtle Bro の人柄・見た目（全コマ共通で一貫させる基本設定）
KAME_PERSONALITY_PHRASE = (
    "Turtle Bro is a friendly, cheerful young sea turtle who narrates Japanese folktales with dry wit. "
    "Brown skin with cream-colored plate lines on the face, big glossy brown eyes, rosy cheeks, "
    "cream belly, sea turtle flippers, no eyebrows, no clothing."
)

# 本編（水彩画）とはあえて違う、はっきりした絵柄にする
KAME_STYLE = (
    "same art style as the attached reference: clean cartoon illustration, smooth glossy shading, "
    "bold clean outlines, plain white background, no text, no logos"
)

# 基準画像（マスター）づくりの案内用プロンプト（ref_images/kame_oyaji_master.png として保存する）
KAME_MASTER_PROMPT = (
    "Using the attached image as the exact design reference, draw the character \"Turtle Bro\" "
    "front-facing and centered, upper body only (head, chest and both front flippers).\n"
    f"{KAME_PERSONALITY_PHRASE}\n"
    "Keep the face, colors, plate lines, eyes, cheeks, belly and flippers exactly the same as the reference.\n"
    f"{KAME_STYLE}"
)

# 顔・表情のブレを防ぐための禁止事項（毎コマのプロンプトに自動挿入する）
KAME_NEGATIVE_CONSTRAINT = (
    "Do not change the face shape, eye shape, shell pattern, or coloring from the attached "
    "master reference image. Keep facial identity 100% identical to the reference image."
)

# サムネイル用「隅にちょこんと登場する」Turtle Broポーズ生成プロンプト
# ref_images/kame_oyaji_thumbnail_pose.png として保存する（背景透過が必須）
KAME_THUMBNAIL_POSE_PROMPT = (
    f"[REFERENCE IMAGE: Attached image is the master reference image of Turtle Bro. "
    f"{KAME_NEGATIVE_CONSTRAINT}]\n"
    "A single small isolated illustration of Turtle Bro, cropped closely to just the head and "
    "upper body, peeking or waving gently from one side, as if greeting the viewer from a corner "
    "of the screen.\n"
    "IMPORTANT: Fully transparent background (PNG with alpha channel). No background elements, "
    "no ground, no water, no scenery — only the character itself, tightly cropped.\n"
    f"{KAME_STYLE}"
)

# コマアニメの構図（決定済み）
KAME_COMPOSITION = {
    "intro": (
        "Upper body only, Turtle Bro resting his flippers on the edge of the frame as if "
        "leaning on the screen, gesturing gently with one flipper while speaking to the viewer."
    ),
    "outro": (
        "Upper body of Turtle Bro emerging from the right or left edge of the frame, "
        "speaking to the viewer as the story closes."
    ),
}

# 口の開閉パターン（トーク中のループ用）とまばたきの挿入間隔
_KAME_MOUTH_CYCLE = [
    "mouth closed, calm resting expression",
    "mouth slightly open, beginning to speak",
    "mouth open, mid-speech",
    "mouth slightly open, closing",
]
_KAME_BLINK_EVERY = 5  # このコマおきに、まばたきコマに差し替える


def generate_kame_frame_prompts(kind, num_frames, dirs):
    """
    Turtle Broの冒頭(intro)・最後(outro)用パラパラ漫画のコマプロンプトを生成する。
    kind: "intro" または "outro"
    戻り値: シーンリスト（scene一覧と同じ形式：scene_id, image_prompt, ref_image, output_path, status）
    """
    composition = KAME_COMPOSITION[kind]
    frames = []
    for i in range(1, num_frames + 1):
        if i % _KAME_BLINK_EVERY == 0:
            state = "eyes closed in a gentle, natural blink, mouth closed"
        else:
            state = _KAME_MOUTH_CYCLE[(i - 1) % len(_KAME_MOUTH_CYCLE)]

        prompt = (
            f"[REFERENCE IMAGE: Attached image is the master reference image of Turtle Bro. "
            f"{KAME_NEGATIVE_CONSTRAINT}]\n"
            f"{KAME_PERSONALITY_PHRASE}\n"
            f"{composition}\n"
            f"Frame {i:02d} of {num_frames:02d} ({kind} sequence): {state}.\n"
            f"{KAME_STYLE}"
        )

        frame_id = f"kame_{kind}_frame_{i:02d}"
        frames.append({
            "scene_id": frame_id,
            "kind": kind,
            "frame_number": i,
            "image_prompt": prompt,
            "ref_image": dirs["master_ref"],
            "output_path": os.path.join(dirs[kind], f"frame_{i:02d}.png"),
            "status": "pending",
        })
    return frames


def write_kame_prompts_txt(intro_frames, outro_frames, path, dirs):
    """半自動ワークフロー用：Turtle Broのコマプロンプト一覧を prompts.txt 形式で書き出す"""
    lines = []
    lines.append("=== Turtle Bro コマアニメ プロンプト一覧 ===")
    lines.append("")
    lines.append("【手順】")
    lines.append(f"1. まず {dirs['master_ref']} を画像生成ツールに参照画像として添付してください。")
    lines.append("2. 添付した状態のまま、各コマのプロンプトを1つずつ貼り付けて生成してください。")
    lines.append("3. 生成した画像は、各コマの【保存先】に指定されたファイル名で保存してください。")
    lines.append("")
    lines.append("=" * 50)
    lines.append("")

    for label, frames in (("■ 冒頭シーン（intro）", intro_frames), ("■ 最後のシーン（outro）", outro_frames)):
        lines.append(label)
        lines.append("")
        for f in frames:
            lines.append(f"--- {f['scene_id']} ---")
            lines.append(f"【⚠️ 要添付】: {f['ref_image']}")
            lines.append(f"【保存先】: {f['output_path']}")
            lines.append("【プロンプト】:")
            lines.append(f["image_prompt"])
            lines.append("")
        lines.append("-" * 40)
        lines.append("")

    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))

# カラーパレット
C_BG          = "#F5F7FA"
C_CARD        = "#FFFFFF"
C_HEADER_BG   = "#EAF4FF"
C_HEADER_BORDER = "#C5DFF8"
C_TEXT_MAIN   = "#1E2B3A"
C_TEXT_SUB    = "#6B7C93"
C_TEXT_MUTED  = "#A0AEC0"
C_ACCENT_BLUE = "#3A7BD5"
C_ACCENT_BLUE_HOVER = "#2C5FAA"
C_ACCENT_PURPLE = "#7C5CBF"
C_ACCENT_PURPLE_HOVER = "#6144A3"
C_ACCENT_ORANGE = "#E07B39"
C_ACCENT_ORANGE_HOVER = "#C4632A"
C_SUCCESS     = "#2ECC71"
C_WARNING     = "#F39C12"
C_ERROR       = "#E74C3C"
C_DIVIDER     = "#E2E8F0"
C_PROGRESS_BG = "#E2E8F0"
C_PROGRESS_FG = "#3A7BD5"
C_CARD_BORDER = "#E2E8F0"


# ==========================================
# ウィジェットヘルパー
# ==========================================

def make_card(parent, **kwargs):
    """角丸の白いカード"""
    return ctk.CTkFrame(
        parent,
        fg_color=C_CARD,
        corner_radius=10,
        border_width=1,
        border_color=C_CARD_BORDER,
        **kwargs
    )


def make_section_label(parent, text):
    """セクション見出し"""
    ctk.CTkLabel(
        parent,
        text=text,
        font=ctk.CTkFont(family="Helvetica", size=13, weight="bold"),
        text_color=C_TEXT_MAIN,
        anchor="w"
    ).pack(anchor="w", padx=2, pady=(14, 4))


def make_field_label(parent, text):
    """フィールドラベル"""
    ctk.CTkLabel(
        parent,
        text=text,
        font=ctk.CTkFont(size=12),
        text_color=C_TEXT_SUB,
        anchor="w"
    ).pack(anchor="w", padx=16, pady=(10, 3))


def make_step_header(parent, step_num, title, desc=None, optional=False):
    """
    「STEP n  タイトル」という丸バッジ付きの見出しと、その下に説明文を表示する。
    半自動ワークフローのように「どの順番で何を押せばいいか」が
    分かりにくい操作の案内に使う。
    """
    row = ctk.CTkFrame(parent, fg_color="transparent")
    row.pack(fill="x", padx=16, pady=(18, 2))

    badge = ctk.CTkLabel(
        row,
        text=str(step_num),
        font=ctk.CTkFont(size=13, weight="bold"),
        text_color="#FFFFFF",
        fg_color=C_ACCENT_ORANGE,
        corner_radius=13,
        width=26,
        height=26
    )
    badge.pack(side="left", padx=(0, 10))

    title_text = f"STEP {step_num}　{title}" + ("（任意）" if optional else "")
    ctk.CTkLabel(
        row,
        text=title_text,
        font=ctk.CTkFont(size=14, weight="bold"),
        text_color=C_TEXT_MAIN,
        anchor="w"
    ).pack(side="left")

    if desc:
        ctk.CTkLabel(
            parent,
            text=desc,
            font=ctk.CTkFont(size=11),
            text_color=C_TEXT_SUB,
            anchor="w",
            wraplength=560,
            justify="left"
        ).pack(anchor="w", padx=(52, 16), pady=(2, 8))


# ==========================================
# メインアプリ
# ==========================================

# ==========================================
# メインアプリ
# ==========================================

class WatercolorApp(ctk.CTk):

    def __init__(self):
        super().__init__()

        self.title(APP_TITLE)
        self.geometry(f"{WIN_WIDTH}x{WIN_HEIGHT}")
        self.minsize(760, 600)
        self.configure(fg_color=C_BG)

        # 裏の処理から画面を直接触らないための順番待ちの箱（メインの処理が80ミリ秒ごとに取り出して実行する）
        self._ui_queue = queue.Queue()

        # 状態変数
        self.story_file_path = None
        self.story_text_cache = None
        self.current_title = ""
        self._streamdeck_listener = None
        self.current_scenes = None
        self.current_progress_path = None
        self.current_project_dirs = None
        self.analysis_complete = True
        self.last_video_output_path = None
        self.config_data = {}

        self.report_callback_exception = self._on_tk_exception
        self.after(100, self._set_icon)

        self._build_ui()
        self._load_config()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(80, self._drain_ui_queue)
        self.after(300, self._startup_tasks)
        logger.info("起動しました %s", APP_TITLE)

    # ------------------------------------------
    # 画面更新の安全化
    # ------------------------------------------
    def _ui(self, func, *args, **kwargs):
        """裏の処理から呼ぶ：画面の更新をメインの処理に頼む"""
        self._ui_queue.put((func, args, kwargs))

    def _drain_ui_queue(self):
        try:
            while True:
                func, args, kwargs = self._ui_queue.get_nowait()
                try:
                    func(*args, **kwargs)
                except Exception as e:  # noqa: BLE001
                    self._show_error("画面の更新中にエラーが起きました。", e)
        except queue.Empty:
            pass
        self.after(80, self._drain_ui_queue)

    def _on_tk_exception(self, exc_type, exc_value, exc_tb):
        detail = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        logger.error("画面の処理でエラー:\n%s", detail)
        self._show_error("操作中にエラーが起きました。", exc_value, detail=detail)

    # ------------------------------------------
    # エラー表示（日本語・全文表示・全文コピー）
    # ------------------------------------------
    def _show_error(self, headline, exc=None, detail=None):
        cause, fix = explain_error(exc) if exc is not None else ("", "")
        if detail is None and exc is not None:
            detail = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        lines = [f"❌  {headline}"]
        if cause:
            lines.append(f"原因：{cause}")
        if fix:
            lines.append(f"直し方：{fix}")
        summary = "\n".join(lines)
        full = summary + (f"\n\n── 詳しい内容（相談するときはこれも貼ってください） ──\n{detail}" if detail else "")
        full += f"\n\n（{APP_TITLE} / 記録：{LOG_PATH}）"
        logger.error("%s\n%s", summary, detail or "")
        try:
            self._set_status(summary, "error")
        except Exception:
            pass
        try:
            win = ctk.CTkToplevel(self)
            win.title("エラー")
            win.geometry("640x420")
            win.configure(fg_color=C_BG)
            box = ctk.CTkTextbox(win, wrap="word", font=ctk.CTkFont(size=12), fg_color="#FFFFFF",
                                 text_color=C_TEXT_MAIN, border_width=1, border_color=C_DIVIDER)
            box.pack(fill="both", expand=True, padx=16, pady=(16, 8))
            box.insert("1.0", full)
            box.configure(state="disabled")
            row = ctk.CTkFrame(win, fg_color="transparent")
            row.pack(fill="x", padx=16, pady=(0, 14))
            copy_btn = self._btn(row, "📋  全文をコピー", None, "blue", width=150)

            def _copy():
                if self._copy_text_to_clipboard(full):
                    copy_btn.configure(text="✅  コピーしました")
            copy_btn.configure(command=_copy)
            copy_btn.pack(side="left")
            self._btn(row, "閉じる", win.destroy, "gray", width=90).pack(side="right")
            win.after(150, win.lift)
        except Exception:
            pass

    # ------------------------------------------
    def _set_icon(self):
        try:
            script_dir = os.path.dirname(os.path.abspath(__file__))
            icon_path = os.path.join(script_dir, "icon.png")
            if os.path.exists(icon_path):
                from PIL import Image as PILImage, ImageTk
                self._icon_img = ImageTk.PhotoImage(PILImage.open(icon_path).resize((128, 128)))
                self.iconphoto(True, self._icon_img)
        except Exception:
            pass

    # ------------------------------------------
    # 部品づくりの共通処理
    # ------------------------------------------
    _BTN_COLORS = {
        "blue":   (C_ACCENT_BLUE, C_ACCENT_BLUE_HOVER),
        "purple": (C_ACCENT_PURPLE, C_ACCENT_PURPLE_HOVER),
        "orange": (C_ACCENT_ORANGE, C_ACCENT_ORANGE_HOVER),
        "gray":   ("#4A5568", "#2D3748"),
    }

    def _btn(self, parent, text, command, color="blue", height=38, width=None, size=12, state="normal"):
        fg, hover = self._BTN_COLORS[color]
        kw = dict(text=text, command=command, height=height, corner_radius=8, fg_color=fg,
                  hover_color=hover, font=ctk.CTkFont(size=size, weight="bold"), text_color="#FFFFFF",
                  state=state)
        if width:
            kw["width"] = width
        return ctk.CTkButton(parent, **kw)

    def _note(self, parent, text, padx=16, pady=(0, 10), size=11, color=None, wrap=780):
        lbl = ctk.CTkLabel(parent, text=text, font=ctk.CTkFont(size=size), text_color=color or C_TEXT_SUB,
                           anchor="w", justify="left", wraplength=wrap)
        lbl.pack(anchor="w", padx=padx, pady=pady)
        return lbl

    # ------------------------------------------
    def _build_ui(self):
        # ── ヘッダー（名前のすぐ横に by Urushihara とバージョン）──
        header = ctk.CTkFrame(self, fg_color=C_HEADER_BG, corner_radius=0, border_width=1,
                              border_color=C_HEADER_BORDER, height=84)
        header.pack(fill="x", side="top")
        header.pack_propagate(False)
        header_inner = ctk.CTkFrame(header, fg_color="transparent")
        header_inner.pack(expand=True, fill="both", padx=28)

        ctk.CTkLabel(header_inner, text=f"🎨  {APP_NAME}",
                     font=ctk.CTkFont(family="Helvetica", size=22, weight="bold"),
                     text_color=C_TEXT_MAIN, anchor="w").pack(side="left")
        ctk.CTkLabel(header_inner, text=f"by {APP_AUTHOR}   v{APP_VERSION}",
                     font=ctk.CTkFont(size=12), text_color=C_TEXT_SUB, anchor="sw").pack(side="left", padx=(12, 0), pady=(10, 0))
        ctk.CTkLabel(header_inner, text="日本の昔話 × 動く水彩画 × 英語ナレーション",
                     font=ctk.CTkFont(size=12), text_color=C_TEXT_SUB, anchor="e").pack(side="right")

        # ── スクロールエリア ──
        self.scroll = ctk.CTkScrollableFrame(self, fg_color=C_BG, scrollbar_button_color=C_DIVIDER,
                                             scrollbar_button_hover_color=C_TEXT_MUTED, corner_radius=0)
        self.scroll.pack(fill="both", expand=True)
        content = self.scroll
        PAD = 24

        # ── プロジェクト ──
        make_section_label(content, "📂  プロジェクト")
        card_proj = make_card(content)
        card_proj.pack(fill="x", padx=PAD, pady=(0, 6))
        self.project_label = ctk.CTkLabel(card_proj, text="まだプロジェクトがありません（①でストーリーを読み込んで始めます）",
                                          font=ctk.CTkFont(size=12, weight="bold"), text_color=C_TEXT_MAIN,
                                          anchor="w", justify="left", wraplength=780)
        self.project_label.pack(anchor="w", padx=16, pady=(12, 6))
        proj_row = ctk.CTkFrame(card_proj, fg_color="transparent")
        proj_row.pack(fill="x", padx=16, pady=(0, 12))
        self._btn(proj_row, "📂  プロジェクトを開く", self._open_project_dialog, "blue").pack(side="left", padx=(0, 8))
        self.open_project_folder_btn = self._btn(proj_row, "📁  フォルダを開く", self._open_project_folder, "gray",
                                                 state="disabled")
        self.open_project_folder_btn.pack(side="left")

        # ── ① ストーリー入力 ──
        make_section_label(content, "①  📖  ストーリー入力")
        card3 = make_card(content)
        card3.pack(fill="x", padx=PAD, pady=(0, 6))
        self._note(card3, "昔話の本文のテキストファイル（.txt）を選びます。1行目が題名として使われます。", pady=(12, 8), size=12)
        story_row = ctk.CTkFrame(card3, fg_color="transparent")
        story_row.pack(fill="x", padx=16, pady=(0, 8))
        self.txt_btn = self._btn(story_row, "📄  テキストファイルを読み込む", self._load_txt, "blue", height=44, size=13)
        self.txt_btn.pack(side="left", expand=True, fill="x")
        file_frame = ctk.CTkFrame(card3, fg_color="#F8FAFC", corner_radius=8, height=36)
        file_frame.pack(fill="x", padx=16, pady=(4, 10))
        file_frame.pack_propagate(False)
        self.file_label = ctk.CTkLabel(file_frame, text="ファイルが選択されていません", font=ctk.CTkFont(size=12),
                                       text_color=C_TEXT_MUTED, anchor="w")
        self.file_label.pack(anchor="w", padx=12, fill="both", expand=True)

        settings_row = ctk.CTkFrame(card3, fg_color="transparent")
        settings_row.pack(fill="x", padx=16, pady=(0, 14))
        left_col = ctk.CTkFrame(settings_row, fg_color="transparent")
        left_col.pack(side="left", expand=True, fill="both", padx=(0, 12))
        ctk.CTkLabel(left_col, text="シーンの数（目安）", font=ctk.CTkFont(size=12), text_color=C_TEXT_SUB,
                     anchor="w").pack(anchor="w")
        self.count_label = ctk.CTkLabel(left_col, text="45 シーン", font=ctk.CTkFont(size=18, weight="bold"),
                                        text_color=C_ACCENT_BLUE, anchor="w")
        self.count_label.pack(anchor="w", pady=(2, 0))
        self.count_slider = ctk.CTkSlider(left_col, from_=30, to=55, number_of_steps=25, command=self._on_slider,
                                          progress_color=C_ACCENT_BLUE, button_color=C_ACCENT_BLUE,
                                          button_hover_color=C_ACCENT_BLUE_HOVER, fg_color=C_PROGRESS_BG, height=16)
        self.count_slider.set(45)
        self.count_slider.pack(fill="x", pady=(4, 0))
        right_col = ctk.CTkFrame(settings_row, fg_color="#F0F7FF", corner_radius=8)
        right_col.pack(side="left", expand=True, fill="both")
        for icon, name, desc in [
            ("🐢", "Turtle Bro", "最初から最後まで物語を語る"),
            ("🎨", "絵", "1枚で成立する水彩画"),
            ("🎬", "用途", "英語圏の大人向け YouTube 動画"),
        ]:
            row = ctk.CTkFrame(right_col, fg_color="transparent")
            row.pack(fill="x", padx=10, pady=2)
            ctk.CTkLabel(row, text=icon, font=ctk.CTkFont(size=14), width=24).pack(side="left")
            ctk.CTkLabel(row, text=f" {name}", font=ctk.CTkFont(size=11, weight="bold"),
                         text_color=C_TEXT_MAIN).pack(side="left")
            ctk.CTkLabel(row, text=f"  {desc}", font=ctk.CTkFont(size=11), text_color=C_TEXT_SUB).pack(side="left")

        # ── ② シーン分析（Web版 Claude とのコピペ）──
        make_section_label(content, "②  🧠  シーン分析（Web版 Claude）")
        card_an = make_card(content)
        card_an.pack(fill="x", padx=PAD, pady=(0, 6))
        self._note(card_an,
                   "1. 下のボタンで分析用の指示文をコピーし、ブラウザで Claude を開きます。\n"
                   "2. Claude の入力欄に貼り付けて（⌘V）送信します。\n"
                   "3. 答えが出たら、答えの下のコピーボタンでコピーし、この下の欄に貼り付けて「答えを取り込む」を押します。\n"
                   "　 答えが途中で終わった場合は、Claude に「continue」と送り、続きも同じように貼り付けて取り込みます。",
                   pady=(12, 8))
        self.gen_btn = self._btn(card_an, "📋  指示文をコピーして Claude を開く", self._on_copy_analysis_prompt,
                                 "orange", height=50, size=15)
        self.gen_btn.pack(fill="x", padx=16, pady=(0, 10))

        ctk.CTkLabel(card_an, text="Claude の答えをここに貼り付け", font=ctk.CTkFont(size=12, weight="bold"),
                     text_color=C_TEXT_MAIN, anchor="w").pack(anchor="w", padx=16, pady=(0, 4))
        self.answer_box = ctk.CTkTextbox(card_an, height=150, corner_radius=8, fg_color="#F8FAFC",
                                         border_color=C_DIVIDER, border_width=1, font=ctk.CTkFont(size=12),
                                         text_color=C_TEXT_MAIN, wrap="word")
        self.answer_box.pack(fill="x", padx=16, pady=(0, 8))
        an_row = ctk.CTkFrame(card_an, fg_color="transparent")
        an_row.pack(fill="x", padx=16, pady=(0, 6))
        self.import_answer_btn = self._btn(an_row, "📥  答えを取り込む", self._on_import_answer, "orange")
        self.import_answer_btn.pack(side="left", padx=(0, 8))
        self._btn(an_row, "📋  クリップボードから貼り付け", self._paste_answer_from_clipboard, "blue").pack(side="left", padx=(0, 8))
        self._btn(an_row, "🗑️  欄を空にする", lambda: self.answer_box.delete("1.0", "end"), "gray").pack(side="left")
        self.analysis_state_label = self._note(card_an, "まだ答えを取り込んでいません。", pady=(4, 12), size=12,
                                               color=C_TEXT_MAIN)

        # ── ③ 絵を用意して動画にする ──
        make_section_label(content, "③  🖐️  絵を用意して動画にする")
        card_manual = make_card(content)
        card_manual.pack(fill="x", padx=PAD, pady=(0, 6))
        self._note(card_manual,
                   "今の版では、絵はお好きな画像生成ツール（Draw Things など）で作って取り込みます。"
                   "Mac の中で自動で作る機能（ComfyUI 連携）は次の段階で入ります。",
                   pady=(12, 4))

        make_step_header(card_manual, 1, "シーンの絵を作って取り込む",
                         desc="一覧の「📋 コピー」で絵のプロンプトをコピー → 画像生成ツールで作って保存 → "
                              "同じ行の「📥 取り込む」で画像を選ぶと、正しい名前（scene_01.png など）で取り込まれます。"
                              "取り込み済みのシーンには ✅ が付きます。")
        step1_btn_row = ctk.CTkFrame(card_manual, fg_color="transparent")
        step1_btn_row.pack(fill="x", padx=(52, 16), pady=(0, 10))
        self.open_images_folder_btn = self._btn(step1_btn_row, "📁  取り込み先フォルダを開く",
                                                self._open_input_images_folder, "purple", state="disabled")
        self.open_images_folder_btn.pack(side="left")

        streamdeck_row = ctk.CTkFrame(card_manual, fg_color="transparent")
        streamdeck_row.pack(fill="x", padx=(52, 16), pady=(0, 4))
        self.streamdeck_var = ctk.BooleanVar(value=False)
        self.streamdeck_switch = ctk.CTkSwitch(streamdeck_row, text="🎹  Stream Deck / ショートカット連携",
                                               variable=self.streamdeck_var, onvalue=True, offvalue=False,
                                               progress_color=C_ACCENT_BLUE, font=ctk.CTkFont(size=12, weight="bold"),
                                               command=self._on_streamdeck_toggle)
        self.streamdeck_switch.pack(side="left")
        self.streamdeck_status_label = self._note(
            card_manual, "OFF（ONにすると ⌘⇧C＝次のプロンプトをコピー／⌘⇧I＝次を取り込む、が使えます。"
                         "初回は「システム設定 ＞ プライバシーとセキュリティ ＞ アクセシビリティ」で許可が必要です）",
            padx=(52, 16), pady=(0, 8))

        ctk.CTkLabel(card_manual, text="📋  シーン一覧　　✅=取り込み済み　⬜=まだ",
                     font=ctk.CTkFont(size=12, weight="bold"), text_color=C_TEXT_MAIN,
                     anchor="w").pack(anchor="w", padx=(52, 16), pady=(0, 6))
        self.prompt_list_scroll = ctk.CTkScrollableFrame(card_manual, height=280, corner_radius=8,
                                                         fg_color="#F8FAFC", border_color=C_DIVIDER, border_width=1)
        self.prompt_list_scroll.pack(fill="x", padx=(52, 16), pady=(0, 8))
        self._refresh_scene_prompt_list()

        make_step_header(card_manual, 2, "絵がそろっているか確認する",
                         desc="足りないシーンがあれば教えてくれます。")
        step2_btn_row = ctk.CTkFrame(card_manual, fg_color="transparent")
        step2_btn_row.pack(fill="x", padx=(52, 16), pady=(0, 10))
        self.check_images_btn = self._btn(step2_btn_row, "🔍  絵を確認する", self._on_check_images, "purple",
                                          state="disabled")
        self.check_images_btn.pack(side="left")

        make_step_header(card_manual, 3, "動画を合成する",
                         desc="ゆっくりしたズーム・パンで1本の動画にまとめます。花びら・光の粒・水面のゆらめきなどは、"
                              "シーン分析で決まった演出に応じて自動で加わります。"
                              "（ふわっとした動きへの本格的な切り替えと、全演出の反映は第5段階で入ります）")
        step3_btn_row = ctk.CTkFrame(card_manual, fg_color="transparent")
        step3_btn_row.pack(fill="x", padx=(52, 16), pady=(0, 6))
        self.assemble_video_btn = self._btn(step3_btn_row, "🎬  動画を合成する", self._on_assemble_video, "orange",
                                            state="disabled")
        self.assemble_video_btn.pack(side="left", padx=(0, 16))
        ctk.CTkLabel(step3_btn_row, text="切り替え：", font=ctk.CTkFont(size=12),
                     text_color=C_TEXT_MAIN).pack(side="left", padx=(0, 6))
        self.transition_var = ctk.StringVar(value="クロスフェード")
        ctk.CTkOptionMenu(step3_btn_row, values=["クロスフェード", "ディップ・トゥ・ブラック", "なし（カット）"],
                          variable=self.transition_var, width=170, fg_color=C_ACCENT_BLUE,
                          button_color=C_ACCENT_BLUE_HOVER, button_hover_color=C_ACCENT_BLUE_HOVER).pack(side="left")

        step3_option_row = ctk.CTkFrame(card_manual, fg_color="transparent")
        step3_option_row.pack(fill="x", padx=(52, 16), pady=(0, 6))
        ctk.CTkLabel(step3_option_row, text="カット割り：", font=ctk.CTkFont(size=12),
                     text_color=C_TEXT_MAIN).pack(side="left", padx=(0, 6))
        self.cut_style_var = ctk.StringVar(value="オフ（1カットのみ）")
        ctk.CTkOptionMenu(step3_option_row,
                          values=["オフ（1カットのみ）", "2カット（全景＋アップ）", "パラパラ漫画（高速カット）"],
                          variable=self.cut_style_var, width=220, fg_color=C_ACCENT_ORANGE,
                          button_color=C_ACCENT_ORANGE_HOVER, button_hover_color=C_ACCENT_ORANGE_HOVER).pack(side="left")
        self._note(card_manual, "本編は「オフ」がおすすめです（新方針のふわっとした動き）。パラパラ漫画は Turtle Bro 用に残しています。",
                   padx=(52, 16), pady=(0, 6))

        # パラパラ漫画の細かい設定（カット割りがパラパラ漫画のときだけ使われる）
        flipbook_row = ctk.CTkFrame(card_manual, fg_color="transparent")
        flipbook_row.pack(fill="x", padx=(52, 16), pady=(0, 12))
        self.flipbook_speed_var = ctk.DoubleVar(value=0.9)
        self.flipbook_jitter_var = ctk.DoubleVar(value=0.0)
        self.flipbook_crop_var = ctk.DoubleVar(value=1.0)
        for label_text, var, lo, hi, steps, fmt in [
            ("コマ速度", self.flipbook_speed_var, 0.4, 2.0, 16, "{:.1f}秒/コマ"),
            ("紙のゆらぎ", self.flipbook_jitter_var, 0.0, 5.0, 20, "{:.1f}px"),
            ("寄り具合", self.flipbook_crop_var, 0.6, 1.3, 14, "×{:.2f}"),
        ]:
            col = ctk.CTkFrame(flipbook_row, fg_color="transparent")
            col.pack(side="left", fill="x", expand=True, padx=(0, 10))
            lbl = ctk.CTkLabel(col, text=f"{label_text}: {fmt.format(var.get())}", font=ctk.CTkFont(size=11),
                               text_color=C_TEXT_SUB, anchor="w")
            lbl.pack(anchor="w")
            ctk.CTkSlider(col, from_=lo, to=hi, number_of_steps=steps, variable=var,
                          progress_color=C_ACCENT_ORANGE, button_color=C_ACCENT_ORANGE_HOVER,
                          command=lambda v, l=lbl, t=label_text, f=fmt: l.configure(text=f"{t}: {f.format(float(v))}")
                          ).pack(fill="x")

        make_step_header(card_manual, 4, "完成した動画を見る", optional=True,
                         desc="動画を見て気づいたこと（発音・テンポ・絵の違和感など）は、下の「レビューメモ」に書き留めておくと、"
                              "次のシーン分析の指示文に自動で入ります。")
        step4_row = ctk.CTkFrame(card_manual, fg_color="transparent")
        step4_row.pack(fill="x", padx=(52, 16), pady=(0, 16))
        self._btn(step4_row, "📁  動画ファイルの場所を開く", self._open_video_output_folder, "blue").pack(side="left")

        # ── 実写ギミック演出（1話に1回だけ本物の写真を登場させる） ──
        make_section_label(content, "④  🖼️  実写ギミック演出（任意・1話に1回）")
        card_gimmick = make_card(content)
        card_gimmick.pack(fill="x", padx=PAD, pady=(0, 6))

        ctk.CTkLabel(
            card_gimmick,
            text="水彩画の世界に、1カットだけ本物の写真（柿・おむすびなど）を登場させる演出です。\n"
                 "「合成」はキャラクターの手元など指定位置に静止画として配置、"
                 "「ローリング」は画面を転がって通過させ、「フラッシュ挿入」は一瞬だけ全画面表示します。",
            font=ctk.CTkFont(size=11),
            text_color=C_TEXT_SUB,
            anchor="w",
            justify="left"
        ).pack(anchor="w", padx=16, pady=(12, 10))

        self.gimmick_suggestion_label = ctk.CTkLabel(
            card_gimmick,
            text="",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=C_ACCENT_ORANGE,
            anchor="w",
            wraplength=760,
            justify="left"
        )
        self.gimmick_suggestion_label.pack(anchor="w", padx=16, pady=(0, 8))

        gimmick_row1 = ctk.CTkFrame(card_gimmick, fg_color="transparent")
        gimmick_row1.pack(fill="x", padx=16, pady=(0, 8))

        ctk.CTkLabel(
            gimmick_row1, text="対象シーン：", font=ctk.CTkFont(size=12), text_color=C_TEXT_MAIN
        ).pack(side="left", padx=(0, 6))

        self.gimmick_scene_var = ctk.StringVar(value="")
        self.gimmick_scene_menu = ctk.CTkOptionMenu(
            gimmick_row1,
            values=["（シーン分析後に選択可能）"],
            variable=self.gimmick_scene_var,
            width=180,
            fg_color=C_ACCENT_BLUE,
            button_color=C_ACCENT_BLUE_HOVER,
            button_hover_color=C_ACCENT_BLUE_HOVER
        )
        self.gimmick_scene_menu.pack(side="left", padx=(0, 16))

        ctk.CTkLabel(
            gimmick_row1, text="表示方法：", font=ctk.CTkFont(size=12), text_color=C_TEXT_MAIN
        ).pack(side="left", padx=(0, 6))

        self.gimmick_mode_var = ctk.StringVar(value="合成（画面内に配置）")
        self.gimmick_mode_menu = ctk.CTkOptionMenu(
            gimmick_row1,
            values=["合成（画面内に配置）", "ローリング（転がって通過）", "フラッシュ挿入（一瞬全画面）"],
            variable=self.gimmick_mode_var,
            width=210,
            fg_color=C_ACCENT_BLUE,
            button_color=C_ACCENT_BLUE_HOVER,
            button_hover_color=C_ACCENT_BLUE_HOVER
        )
        self.gimmick_mode_menu.pack(side="left")

        gimmick_row2 = ctk.CTkFrame(card_gimmick, fg_color="transparent")
        gimmick_row2.pack(fill="x", padx=16, pady=(0, 8))

        self.gimmick_pick_btn = ctk.CTkButton(
            gimmick_row2,
            text="📁  実写アイテム画像を選ぶ（背景透過PNG推奨）",
            command=self._pick_gimmick_item_image,
            height=38,
            corner_radius=8,
            fg_color=C_ACCENT_PURPLE,
            hover_color=C_ACCENT_PURPLE_HOVER,
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#FFFFFF"
        )
        self.gimmick_pick_btn.pack(side="left", padx=(0, 10))

        self.gimmick_item_path_label = ctk.CTkLabel(
            gimmick_row2,
            text="未選択",
            font=ctk.CTkFont(size=11),
            text_color=C_TEXT_SUB
        )
        self.gimmick_item_path_label.pack(side="left", padx=(0, 10))

        self.gimmick_position_pick_btn = ctk.CTkButton(
            gimmick_row2,
            text="📍  画像から位置を選ぶ（例：猿の手元をクリック）",
            command=self._pick_gimmick_position_visually,
            height=38,
            corner_radius=8,
            fg_color="#4A5568",
            hover_color="#2D3748",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#FFFFFF"
        )
        self.gimmick_position_pick_btn.pack(side="left")

        gimmick_row3 = ctk.CTkFrame(card_gimmick, fg_color="transparent")
        gimmick_row3.pack(fill="x", padx=16, pady=(0, 8))

        ctk.CTkLabel(
            gimmick_row3, text="配置X(0〜1)：", font=ctk.CTkFont(size=11), text_color=C_TEXT_MAIN
        ).pack(side="left", padx=(0, 4))
        self.gimmick_pos_x_entry = ctk.CTkEntry(gimmick_row3, width=50)
        self.gimmick_pos_x_entry.insert(0, "0.5")
        self.gimmick_pos_x_entry.pack(side="left", padx=(0, 12))

        ctk.CTkLabel(
            gimmick_row3, text="配置Y(0〜1)：", font=ctk.CTkFont(size=11), text_color=C_TEXT_MAIN
        ).pack(side="left", padx=(0, 4))
        self.gimmick_pos_y_entry = ctk.CTkEntry(gimmick_row3, width=50)
        self.gimmick_pos_y_entry.insert(0, "0.5")
        self.gimmick_pos_y_entry.pack(side="left", padx=(0, 12))

        ctk.CTkLabel(
            gimmick_row3, text="サイズ比率：", font=ctk.CTkFont(size=11), text_color=C_TEXT_MAIN
        ).pack(side="left", padx=(0, 4))
        self.gimmick_scale_entry = ctk.CTkEntry(gimmick_row3, width=50)
        self.gimmick_scale_entry.insert(0, "0.3")
        self.gimmick_scale_entry.pack(side="left", padx=(0, 12))

        ctk.CTkLabel(
            gimmick_row3, text="フラッシュ秒数：", font=ctk.CTkFont(size=11), text_color=C_TEXT_MAIN
        ).pack(side="left", padx=(0, 4))
        self.gimmick_flash_duration_entry = ctk.CTkEntry(gimmick_row3, width=50)
        self.gimmick_flash_duration_entry.insert(0, "0.5")
        self.gimmick_flash_duration_entry.pack(side="left", padx=(0, 12))

        ctk.CTkLabel(
            gimmick_row3, text="ローリング方向：", font=ctk.CTkFont(size=11), text_color=C_TEXT_MAIN
        ).pack(side="left", padx=(0, 4))
        self.gimmick_direction_var = ctk.StringVar(value="右→左")
        self.gimmick_direction_menu = ctk.CTkOptionMenu(
            gimmick_row3,
            values=["右→左", "左→右"],
            variable=self.gimmick_direction_var,
            width=90,
            fg_color=C_ACCENT_BLUE,
            button_color=C_ACCENT_BLUE_HOVER,
            button_hover_color=C_ACCENT_BLUE_HOVER
        )
        self.gimmick_direction_menu.pack(side="left")

        gimmick_row4 = ctk.CTkFrame(card_gimmick, fg_color="transparent")
        gimmick_row4.pack(fill="x", padx=16, pady=(4, 14))

        self.gimmick_apply_btn = ctk.CTkButton(
            gimmick_row4,
            text="✅  このシーンに設定する",
            command=self._apply_gimmick_item,
            height=38,
            corner_radius=8,
            fg_color=C_ACCENT_ORANGE,
            hover_color=C_ACCENT_ORANGE_HOVER,
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#FFFFFF"
        )
        self.gimmick_apply_btn.pack(side="left", padx=(0, 8))

        self.gimmick_clear_btn = ctk.CTkButton(
            gimmick_row4,
            text="🗑️  設定を解除する",
            command=self._clear_gimmick_item,
            height=38,
            corner_radius=8,
            fg_color="#4A5568",
            hover_color="#2D3748",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#FFFFFF"
        )
        self.gimmick_clear_btn.pack(side="left")

        self.gimmick_item_image_path = None

        # ── Turtle Bro 素材ジェネレーター（全話共通・パラパラ漫画） ──
        make_section_label(content, "⑤  🐢  Turtle Bro 素材ジェネレーター（任意・最初に作れば使い回せます）")
        card_kame = make_card(content)
        card_kame.pack(fill="x", padx=PAD, pady=(0, 6))

        ctk.CTkLabel(
            card_kame,
            text="Turtle Broは毎話の冒頭・最後に登場する共通キャラクターです。まず下のマスターシートを1枚作り、\n"
                 "そのあとセットごとに冒頭・最後のコマアニメ（パラパラ漫画）を生成します。",
            font=ctk.CTkFont(size=11),
            text_color=C_TEXT_SUB,
            anchor="w",
            justify="left"
        ).pack(anchor="w", padx=16, pady=(12, 10))

        # マスターシート行
        kame_master_row = ctk.CTkFrame(card_kame, fg_color="transparent")
        kame_master_row.pack(fill="x", padx=16, pady=(0, 10))

        ctk.CTkButton(
            kame_master_row,
            text="📋  マスターシートのプロンプトをコピー",
            command=self._copy_kame_master_prompt,
            height=38,
            corner_radius=8,
            fg_color=C_ACCENT_PURPLE,
            hover_color=C_ACCENT_PURPLE_HOVER,
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#FFFFFF"
        ).pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            kame_master_row,
            text="📁  保存先フォルダを開く（ref_images）",
            command=self._open_kame_ref_folder,
            height=38,
            corner_radius=8,
            fg_color=C_ACCENT_BLUE,
            hover_color=C_ACCENT_BLUE_HOVER,
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#FFFFFF"
        ).pack(side="left")

        ctk.CTkLabel(
            card_kame,
            text=f"生成した画像は次の名前で保存してください: {get_kame_dirs(1)['master_ref']}",
            font=ctk.CTkFont(size=11),
            text_color=C_TEXT_SUB,
            anchor="w",
            wraplength=760,
            justify="left"
        ).pack(anchor="w", padx=16, pady=(0, 14))

        # セット選択・コマ生成行
        kame_set_row = ctk.CTkFrame(card_kame, fg_color="transparent")
        kame_set_row.pack(fill="x", padx=16, pady=(0, 6))

        ctk.CTkLabel(
            kame_set_row,
            text="セット番号：",
            font=ctk.CTkFont(size=12),
            text_color=C_TEXT_MAIN
        ).pack(side="left", padx=(0, 6))

        self.kame_set_var = ctk.StringVar(value="1")
        self.kame_set_menu = ctk.CTkOptionMenu(
            kame_set_row,
            values=["1", "2", "3", "4", "5"],
            variable=self.kame_set_var,
            width=70,
            fg_color=C_ACCENT_BLUE,
            button_color=C_ACCENT_BLUE_HOVER,
            button_hover_color=C_ACCENT_BLUE_HOVER
        )
        self.kame_set_menu.pack(side="left", padx=(0, 16))

        ctk.CTkLabel(
            kame_set_row,
            text="コマ数（各シーン）：",
            font=ctk.CTkFont(size=12),
            text_color=C_TEXT_MAIN
        ).pack(side="left", padx=(0, 6))

        self.kame_frames_var = ctk.StringVar(value="12")
        self.kame_frames_menu = ctk.CTkOptionMenu(
            kame_set_row,
            values=["8", "10", "12", "15", "20"],
            variable=self.kame_frames_var,
            width=70,
            fg_color=C_ACCENT_BLUE,
            button_color=C_ACCENT_BLUE_HOVER,
            button_hover_color=C_ACCENT_BLUE_HOVER
        )
        self.kame_frames_menu.pack(side="left")

        kame_gen_row = ctk.CTkFrame(card_kame, fg_color="transparent")
        kame_gen_row.pack(fill="x", padx=16, pady=(8, 14))

        self.kame_generate_btn = ctk.CTkButton(
            kame_gen_row,
            text="🎞️  このセットのコマプロンプトを生成する",
            command=self._on_generate_kame_frames,
            height=40,
            corner_radius=8,
            fg_color=C_ACCENT_ORANGE,
            hover_color=C_ACCENT_ORANGE_HOVER,
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#FFFFFF"
        )
        self.kame_generate_btn.pack(side="left", padx=(0, 8))

        self.kame_open_folder_btn = ctk.CTkButton(
            kame_gen_row,
            text="📁  このセットの画像フォルダを開く",
            command=self._open_kame_set_folder,
            height=40,
            corner_radius=8,
            fg_color=C_ACCENT_BLUE,
            hover_color=C_ACCENT_BLUE_HOVER,
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#FFFFFF"
        )
        self.kame_open_folder_btn.pack(side="left")

        # コマプロンプト一覧（コピー用）
        ctk.CTkLabel(
            card_kame,
            text="📋  コマプロンプト一覧（各コマの「コピー」でクリップボードにコピーできます）",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=C_TEXT_MAIN,
            anchor="w"
        ).pack(anchor="w", padx=16, pady=(0, 6))

        self.kame_frame_list_scroll = ctk.CTkScrollableFrame(
            card_kame,
            height=220,
            corner_radius=8,
            fg_color="#F8FAFC",
            border_color=C_DIVIDER,
            border_width=1
        )
        self.kame_frame_list_scroll.pack(fill="x", padx=16, pady=(0, 16))

        # 状態変数（コマ生成結果の保持）
        self.current_kame_intro_frames = None
        self.current_kame_outro_frames = None
        self.current_kame_dirs = None

        self._refresh_kame_frame_list()

        # ── サムネイル生成（Turtle Broを隅に配置） ──
        make_section_label(content, "⑥  🖼️  サムネイル生成（任意）")
        card_thumb = make_card(content)
        card_thumb.pack(fill="x", padx=PAD, pady=(0, 6))

        ctk.CTkLabel(
            card_thumb,
            text="まずTurtle Broの「サムネ用ポーズ」（背景透過・隅に置く用の小さな立ち絵）を1枚作り、\n"
                 "その後メインの絵（各話のワンシーン）の隅に控えめに合成します。",
            font=ctk.CTkFont(size=11),
            text_color=C_TEXT_SUB,
            anchor="w",
            justify="left"
        ).pack(anchor="w", padx=16, pady=(12, 10))

        thumb_pose_row = ctk.CTkFrame(card_thumb, fg_color="transparent")
        thumb_pose_row.pack(fill="x", padx=16, pady=(0, 10))

        ctk.CTkButton(
            thumb_pose_row,
            text="📋  サムネ用ポーズのプロンプトをコピー",
            command=self._copy_kame_thumbnail_pose_prompt,
            height=38,
            corner_radius=8,
            fg_color=C_ACCENT_PURPLE,
            hover_color=C_ACCENT_PURPLE_HOVER,
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#FFFFFF"
        ).pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            thumb_pose_row,
            text="📁  保存先フォルダを開く",
            command=self._open_kame_ref_folder,
            height=38,
            corner_radius=8,
            fg_color=C_ACCENT_BLUE,
            hover_color=C_ACCENT_BLUE_HOVER,
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#FFFFFF"
        ).pack(side="left")

        ctk.CTkLabel(
            card_thumb,
            text=f"生成した画像は次の名前で保存してください: {get_kame_dirs(1)['thumbnail_pose']}",
            font=ctk.CTkFont(size=11),
            text_color=C_TEXT_SUB,
            anchor="w",
            wraplength=760,
            justify="left"
        ).pack(anchor="w", padx=16, pady=(0, 14))

        thumb_main_row = ctk.CTkFrame(card_thumb, fg_color="transparent")
        thumb_main_row.pack(fill="x", padx=16, pady=(0, 8))

        self.thumb_pick_btn = ctk.CTkButton(
            thumb_main_row,
            text="📁  メイン絵（サムネの土台）を選ぶ",
            command=self._pick_thumbnail_main_image,
            height=38,
            corner_radius=8,
            fg_color=C_ACCENT_PURPLE,
            hover_color=C_ACCENT_PURPLE_HOVER,
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#FFFFFF"
        )
        self.thumb_pick_btn.pack(side="left", padx=(0, 10))

        self.thumb_main_path_label = ctk.CTkLabel(
            thumb_main_row, text="未選択", font=ctk.CTkFont(size=11), text_color=C_TEXT_SUB
        )
        self.thumb_main_path_label.pack(side="left")

        thumb_opt_row = ctk.CTkFrame(card_thumb, fg_color="transparent")
        thumb_opt_row.pack(fill="x", padx=16, pady=(0, 8))

        ctk.CTkLabel(
            thumb_opt_row, text="配置位置：", font=ctk.CTkFont(size=12), text_color=C_TEXT_MAIN
        ).pack(side="left", padx=(0, 6))

        self.thumb_corner_var = ctk.StringVar(value="右下")
        self.thumb_corner_menu = ctk.CTkOptionMenu(
            thumb_opt_row,
            values=["右下", "左下", "右上", "左上"],
            variable=self.thumb_corner_var,
            width=100,
            fg_color=C_ACCENT_BLUE,
            button_color=C_ACCENT_BLUE_HOVER,
            button_hover_color=C_ACCENT_BLUE_HOVER
        )
        self.thumb_corner_menu.pack(side="left", padx=(0, 16))

        ctk.CTkLabel(
            thumb_opt_row, text="サイズ比率：", font=ctk.CTkFont(size=12), text_color=C_TEXT_MAIN
        ).pack(side="left", padx=(0, 6))
        self.thumb_scale_entry = ctk.CTkEntry(thumb_opt_row, width=60)
        self.thumb_scale_entry.insert(0, "0.22")
        self.thumb_scale_entry.pack(side="left")

        thumb_gen_row = ctk.CTkFrame(card_thumb, fg_color="transparent")
        thumb_gen_row.pack(fill="x", padx=16, pady=(4, 14))

        self.thumb_generate_btn = ctk.CTkButton(
            thumb_gen_row,
            text="✅  サムネイルを合成する",
            command=self._on_generate_thumbnail,
            height=40,
            corner_radius=8,
            fg_color=C_ACCENT_ORANGE,
            hover_color=C_ACCENT_ORANGE_HOVER,
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#FFFFFF"
        )
        self.thumb_generate_btn.pack(side="left", padx=(0, 8))

        self.thumb_open_output_btn = ctk.CTkButton(
            thumb_gen_row,
            text="📁  出力フォルダを開く",
            command=self._open_thumbnail_output_folder,
            height=40,
            corner_radius=8,
            fg_color=C_ACCENT_BLUE,
            hover_color=C_ACCENT_BLUE_HOVER,
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#FFFFFF"
        )
        self.thumb_open_output_btn.pack(side="left")

        self.thumb_main_image_path = None
        # ── レビューメモ（動画を見て気づいた点を書き留める） ──
        make_section_label(content, "📝  レビューメモ（動画を見て気づいたこと・直したい点）")
        card_review = make_card(content)
        card_review.pack(fill="x", padx=PAD, pady=(0, 6))

        ctk.CTkLabel(
            card_review,
            text="完成した動画を見て気づいたこと（発音・テンポ・絵の違和感など）や、\n"
                 "直したい点を自由に書き留めておけます。プロジェクトごとに保存されます。",
            font=ctk.CTkFont(size=12),
            text_color=C_TEXT_SUB,
            anchor="w",
            justify="left"
        ).pack(anchor="w", padx=16, pady=(12, 8))

        self.review_notes_box = ctk.CTkTextbox(
            card_review,
            height=140,
            corner_radius=8,
            fg_color="#F8FAFC",
            border_color=C_DIVIDER,
            border_width=1,
            font=ctk.CTkFont(size=13),
            text_color=C_TEXT_MAIN,
            wrap="word"
        )
        self.review_notes_box.pack(fill="x", padx=16, pady=(0, 10))

        review_btn_row = ctk.CTkFrame(card_review, fg_color="transparent")
        review_btn_row.pack(fill="x", padx=16, pady=(0, 14))

        self.review_save_btn = ctk.CTkButton(
            review_btn_row,
            text="💾  この作品用に保存",
            command=self._save_review_notes,
            height=38,
            corner_radius=8,
            fg_color=C_ACCENT_BLUE,
            hover_color=C_ACCENT_BLUE_HOVER,
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#FFFFFF"
        )
        self.review_save_btn.pack(side="left", padx=(0, 8))

        self.review_house_rule_btn = ctk.CTkButton(
            review_btn_row,
            text="⭐  今後の共通ルールに追加",
            command=self._add_to_house_rules,
            height=38,
            corner_radius=8,
            fg_color=C_ACCENT_ORANGE,
            hover_color=C_ACCENT_ORANGE_HOVER,
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#FFFFFF"
        )
        self.review_house_rule_btn.pack(side="left", padx=(0, 8))

        self.review_clear_btn = ctk.CTkButton(
            review_btn_row,
            text="クリア",
            command=self._clear_review_notes,
            height=38,
            width=70,
            corner_radius=8,
            fg_color="transparent",
            hover_color="#EEF2F7",
            border_width=1,
            border_color=C_DIVIDER,
            font=ctk.CTkFont(size=12),
            text_color=C_TEXT_SUB
        )
        self.review_clear_btn.pack(side="left", padx=(8, 0))

        ctk.CTkLabel(
            card_review,
            text="「この作品用に保存」→ 次にこの話をシーン分析するとき、指示文に入ります。\n"
                 "「今後の共通ルールに追加」→ これからのすべての話のシーン分析の指示文に入ります。",
            font=ctk.CTkFont(size=10),
            text_color=C_TEXT_SUB,
            anchor="w",
            justify="left"
        ).pack(anchor="w", padx=16, pady=(0, 8))

        self.house_rules_preview_label = ctk.CTkLabel(
            card_review,
            text="",
            font=ctk.CTkFont(size=10),
            text_color=C_TEXT_MUTED,
            anchor="w",
            wraplength=760,
            justify="left"
        )
        self.house_rules_preview_label.pack(anchor="w", padx=16, pady=(0, 14))
        self._refresh_house_rules_preview()

        # ── 進捗バー ───────────────────────────
        self.progress = ctk.CTkProgressBar(
            content,
            height=8,
            corner_radius=4,
            progress_color=C_PROGRESS_FG,
            fg_color=C_PROGRESS_BG
        )
        self.progress.pack(fill="x", padx=PAD, pady=(0, 6))
        self.progress.set(0)

        # ── ステータスエリア ───────────────────
        status_card = make_card(content)
        status_card.pack(fill="x", padx=PAD, pady=(0, 20))

        status_row = ctk.CTkFrame(status_card, fg_color="transparent")
        status_row.pack(fill="x", padx=16, pady=14)

        self.status_label = ctk.CTkLabel(
            status_row,
            text="ℹ️  準備中…",
            font=ctk.CTkFont(size=12),
            text_color=C_TEXT_SUB,
            anchor="w",
            wraplength=620,
            justify="left"
        )
        self.status_label.pack(side="left", fill="x", expand=True)

        self.copy_status_btn = ctk.CTkButton(
            status_row,
            text="📋  全文をコピー",
            command=self._copy_status,
            width=110,
            height=30,
            corner_radius=8,
            fg_color="transparent",
            hover_color="#EEF2F7",
            border_width=1,
            border_color=C_DIVIDER,
            font=ctk.CTkFont(size=11),
            text_color=C_TEXT_SUB
        )
        self.copy_status_btn.pack(side="right", padx=(10, 0), anchor="n")

    # ==========================================
    # 起動時の処理（旧フォルダの引っ越し確認・前回のプロジェクトの復元）
    # ==========================================

    def _startup_tasks(self):
        try:
            if old_data_exists() and not self.config_data.get("migration_asked"):
                self.config_data["migration_asked"] = True
                self._save_config()
                ok = messagebox.askyesno(
                    "前のフォルダのデータ",
                    "前の版（昔話水彩画ジェネレーター）の作業データが見つかりました。\n\n"
                    f"{OLD_BASE_DIR}\n\n"
                    f"新しいフォルダ（{BASE_DIR}）にコピーしますか？\n"
                    "元のフォルダはそのまま残ります。"
                )
                if ok:
                    copied = copy_old_data()
                    self._set_status(f"✅  前のデータをコピーしました：{', '.join(copied) or 'なし'}", "success")
                    self._refresh_house_rules_preview()
        except Exception as e:  # noqa: BLE001
            self._show_error("前のフォルダのデータをコピーできませんでした。", e)

        last = self.config_data.get("last_project_dir")
        if last and os.path.exists(os.path.join(last, "progress.json")):
            try:
                self._load_project(last, quiet=True)
                self._set_status(
                    f"📂  前回のプロジェクト「{self.current_title}」を開きました。続きから作業できます。", "info")
            except Exception as e:  # noqa: BLE001
                self._show_error("前回のプロジェクトを開けませんでした。", e)
        elif not self.current_scenes:
            self._set_status("ℹ️  ①でストーリーのテキストファイルを読み込んでから、②でシーン分析をしてください。", "info")

    # ==========================================
    # プロジェクト（保存・読み込み・再開）
    # ==========================================

    def _project_dirs_for_title(self, title):
        return get_project_dirs(title)

    def _open_project_dialog(self):
        os.makedirs(PROJECTS_DIR, exist_ok=True)
        path = filedialog.askdirectory(title="開くプロジェクトのフォルダを選んでください", initialdir=PROJECTS_DIR)
        if not path:
            return
        if not os.path.exists(os.path.join(path, "progress.json")):
            self._set_status("⚠️  このフォルダには progress.json がありません。projects の中の題名のフォルダを選んでください。",
                             "error")
            return
        try:
            self._load_project(path)
        except Exception as e:  # noqa: BLE001
            self._show_error("プロジェクトを開けませんでした。", e)

    def _load_project(self, project_dir, quiet=False):
        """progress.json を読み込み、シーン一覧・取り込み済みの絵・進み具合を復元する"""
        progress_path = os.path.join(project_dir, "progress.json")
        with open(progress_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        title = data.get("title") or os.path.basename(project_dir)
        scenes = data.get("scenes") or []
        # 旧版（v1.x）の progress.json も読めるように、足りない項目を補う
        for s in scenes:
            s.setdefault("narration", "")
            s.setdefault("mood", "calm")
            s.setdefault("light", "")
            s.setdefault("composition", "")
            s.setdefault("color_plan", "")
            s.setdefault("linger_seconds", 0.0)
            s.setdefault("effect_type", "ken_burns_only")
            s.setdefault("status", "pending")

        self.current_title = title
        self.current_scenes = scenes
        self.current_project_dirs = get_project_dirs(title) if os.path.normpath(project_dir).startswith(
            os.path.normpath(PROJECTS_DIR)) else self._dirs_from_folder(project_dir)
        self.current_progress_path = progress_path
        self.analysis_complete = bool(data.get("analysis_complete", True))
        self.config_data["last_project_dir"] = project_dir
        self._save_config()

        if scenes:
            check_input_images(scenes, self.current_project_dirs["input_images"])
        self._load_review_notes()
        self._after_scenes_changed()
        if not quiet:
            done = sum(1 for s in scenes if self._scene_image_path(s))
            self._set_status(f"📂  「{title}」を開きました（{len(scenes)}シーン中 {done}枚取り込み済み）。", "success")

    def _dirs_from_folder(self, base):
        dirs = {
            "base": base,
            "progress_json": os.path.join(base, "progress.json"),
            "prompts_txt": os.path.join(base, "prompts.txt"),
            "narration_txt": os.path.join(base, "narration.txt"),
            "input_images": os.path.join(base, "input_images"),
            "output": os.path.join(base, "output"),
            "review_notes": os.path.join(base, "review_notes.txt"),
        }
        os.makedirs(dirs["input_images"], exist_ok=True)
        os.makedirs(dirs["output"], exist_ok=True)
        return dirs

    def _save_current_progress(self):
        """現在のシーン一覧を progress.json に保存する（形式の版・アプリの版・分析の完了状態も残す）"""
        if not self.current_progress_path:
            return
        data = {
            "format_version": PROGRESS_FORMAT_VERSION,
            "app_version": APP_VERSION,
            "saved_at": datetime.now().isoformat(timespec="seconds"),
            "title": (self.current_title or "").strip(),
            "analysis_complete": bool(self.analysis_complete),
            "scenes": self.current_scenes or [],
        }
        tmp = self.current_progress_path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.current_progress_path)
        except Exception as e:  # noqa: BLE001
            self._show_error("作業状態（progress.json）を保存できませんでした。", e)

    def _backup_progress(self):
        """上書きの前に progress.json の控えを残す"""
        if self.current_progress_path and os.path.exists(self.current_progress_path):
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            dst = os.path.join(os.path.dirname(self.current_progress_path), f"progress_backup_{stamp}.json")
            shutil.copy2(self.current_progress_path, dst)
            return dst
        return None

    def _open_project_folder(self):
        if self.current_project_dirs:
            subprocess.run(["open", self.current_project_dirs["base"]], check=False)

    def _after_scenes_changed(self):
        """シーン一覧が変わったあとに、画面の表示とボタンの状態をそろえる"""
        has = bool(self.current_scenes)
        state = "normal" if has else "disabled"
        for b in (self.open_images_folder_btn, self.check_images_btn, self.assemble_video_btn):
            b.configure(state=state)
        self.open_project_folder_btn.configure(state="normal" if self.current_project_dirs else "disabled")
        self._refresh_project_label()
        self._refresh_analysis_state_label()
        self._refresh_scene_prompt_list()
        if self.current_scenes:
            self._show_gimmick_suggestion()

    def _refresh_project_label(self):
        if not self.current_project_dirs:
            self.project_label.configure(text="まだプロジェクトがありません（①でストーリーを読み込んで始めます）")
            return
        scenes = self.current_scenes or []
        done = sum(1 for s in scenes if self._scene_image_path(s))
        self.project_label.configure(
            text=f"『{self.current_title}』　{len(scenes)}シーン／絵 {done}枚取り込み済み\n"
                 f"{self.current_project_dirs['base']}")

    def _refresh_analysis_state_label(self):
        scenes = self.current_scenes or []
        if not scenes:
            self.analysis_state_label.configure(text="まだ答えを取り込んでいません。", text_color=C_TEXT_MAIN)
        elif not self.analysis_complete:
            last_id = max(s["scene_id"] for s in scenes)
            self.analysis_state_label.configure(
                text=f"⏳  ここまで {len(scenes)}シーン取り込みました（シーン{last_id}まで）。"
                     f"Claude に「continue」と送り、続きの答えを貼り付けて取り込んでください。",
                text_color=C_WARNING)
        else:
            moods = {}
            for s in scenes:
                moods[s.get("mood", "calm")] = moods.get(s.get("mood", "calm"), 0) + 1
            mood_text = "、".join(f"{MOOD_LABELS_JA.get(k, k)} {v}" for k, v in moods.items())
            self.analysis_state_label.configure(
                text=f"✅  分析済み：{len(scenes)}シーン（雰囲気：{mood_text}）", text_color=C_SUCCESS)

    # ==========================================
    # ① ストーリー入力
    # ==========================================

    def _on_slider(self, value):
        self.count_label.configure(text=f"{int(round(value))} シーン")

    def _load_txt(self):
        path = filedialog.askopenfilename(title="ストーリーのテキストファイルを選択",
                                          filetypes=[("テキストファイル", "*.txt"), ("すべてのファイル", "*.*")])
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                text = f.read()
        except Exception as e:  # noqa: BLE001
            self._show_error("テキストファイルを読み込めませんでした。", e)
            return
        if not text.strip():
            self._set_status("⚠️  このファイルは空です。本文が入ったファイルを選んでください。", "error")
            return
        self.story_file_path = path
        self.story_text_cache = text
        title = ""
        for line in text.splitlines():
            line = line.strip().strip("【】#").strip()
            if line:
                title = line[:40]
                break
        name = os.path.basename(path)
        self.file_label.configure(text=f"📄  {name}　（題名：{title}）", text_color=C_ACCENT_BLUE)
        if title != self.current_title:
            # 別の話を読み込んだ → 前のプロジェクトとは切り離す（同じ題名のプロジェクトがあれば開く）
            self.current_title = title
            existing = os.path.join(get_project_dirs(title)["base"], "progress.json")
            if os.path.exists(existing):
                self._load_project(os.path.dirname(existing), quiet=True)
                self._set_status(f"📂  「{title}」は前に作業したことがあるので、続きの状態を開きました。", "info")
                return
            self.current_scenes = None
            self.current_project_dirs = None
            self.current_progress_path = None
            self.analysis_complete = True
            self._after_scenes_changed()
        self._set_status(f"📄  「{title}」を読み込みました。②の「指示文をコピーして Claude を開く」へ進んでください。",
                         "success")

    # ==========================================
    # ② シーン分析（Web版 Claude とのコピペ）
    # ==========================================

    def _collect_extra_instructions(self, title):
        parts = []
        rules = load_house_rules()
        if rules:
            parts.append("[Standing rules for every episode]\n" + rules)
        notes_path = get_project_dirs(title)["review_notes"]
        if os.path.exists(notes_path):
            try:
                with open(notes_path, "r", encoding="utf-8") as f:
                    notes = f.read().strip()
                if notes:
                    parts.append("[Review notes for this episode]\n" + notes)
            except Exception:
                pass
        return "\n\n".join(parts) if parts else None

    def _on_copy_analysis_prompt(self):
        if not self.story_text_cache:
            self._set_status("⚠️  先に①でストーリーのテキストファイルを読み込んでください。", "error")
            return
        prompt = build_claude_analysis_prompt(
            self.story_text_cache, target_scenes=int(round(self.count_slider.get())),
            extra_instructions=self._collect_extra_instructions(self.current_title))
        if not self._copy_text_to_clipboard(prompt):
            self._set_status("❌  クリップボードにコピーできませんでした。もう一度押してください。", "error")
            return
        try:
            webbrowser.open(CLAUDE_NEW_URL, new=2)
        except Exception as e:  # noqa: BLE001
            logger.warning("ブラウザを開けませんでした: %s", e)
        self._set_status(
            "📋  指示文をコピーし、ブラウザで Claude を開きました。入力欄に貼り付けて（⌘V）送信してください。\n"
            "答えが出たらコピーして、②の欄に貼り付け、「答えを取り込む」を押します。", "success")

    def _paste_answer_from_clipboard(self):
        try:
            text = self.clipboard_get()
        except Exception:
            text = ""
        if not text:
            try:
                import pyperclip
                text = pyperclip.paste()
            except Exception:
                text = ""
        if not text:
            self._set_status("⚠️  クリップボードが空です。Claude の答えをコピーしてから押してください。", "error")
            return
        self.answer_box.delete("1.0", "end")
        self.answer_box.insert("1.0", text)
        self._set_status(f"📋  貼り付けました（{len(text)}文字）。「答えを取り込む」を押してください。", "info")

    def _on_import_answer(self):
        text = self.answer_box.get("1.0", "end").strip()
        if not text:
            self._set_status("⚠️  欄が空です。Claude の答えを貼り付けてから押してください。", "error")
            return
        if not self.current_title:
            self._set_status("⚠️  先に①でストーリーを読み込むか、📂 でプロジェクトを開いてください。", "error")
            return

        new_scenes, problems, all_done = parse_claude_scene_response(text)
        if not new_scenes:
            self._set_status(
                "⚠️  答えの中にシーンが見つかりませんでした。\n"
                f"原因：{MARK_SCENE} と {MARK_SCENE_END} の目印の行が無いか、答えの一部しか貼り付けられていない可能性があります。\n"
                "直し方：Claude の答えの下にあるコピーボタンで、答え全体をコピーし直して貼り付けてください。",
                "error")
            return

        continuing = bool(self.current_scenes) and not self.analysis_complete
        has_images = bool(self.current_scenes) and any(self._scene_image_path(s) for s in self.current_scenes)

        if continuing and min(s["scene_id"] for s in new_scenes) == 1 and has_images is False \
                and len(new_scenes) >= len(self.current_scenes):
            continuing = False  # 最初から全部答え直したものを貼った場合は、置き換えとして扱う

        if not continuing and self.current_scenes:
            if has_images:
                ok = messagebox.askyesno(
                    "シーン分析をやり直しますか？",
                    "このプロジェクトには、すでに取り込んだ絵があります。\n\n"
                    "新しい分析で上書きすると、取り込み済みの絵とシーンの対応が変わる可能性があります"
                    "（scene_01.png は新しいシーン1として扱われます）。\n\n"
                    "上書きしますか？（今の状態は progress_backup_*.json として控えを残します）")
                if not ok:
                    self._set_status("シーン分析の取り込みをやめました。今のシーン一覧はそのままです。", "info")
                    return
            backup = self._backup_progress()
            if backup:
                logger.info("控えを作成: %s", backup)

        if self.current_project_dirs is None or self.current_progress_path is None:
            dirs = get_project_dirs(self.current_title)
            self.current_project_dirs = dirs
            self.current_progress_path = dirs["progress_json"]

        if continuing:
            self.current_scenes = merge_scene_lists(self.current_scenes, new_scenes)
        else:
            self.current_scenes = new_scenes
        self.analysis_complete = bool(all_done)

        if self.analysis_complete:
            problems += finalize_scene_list(self.current_scenes)
            try:
                write_prompts_txt(self.current_scenes, self.current_project_dirs["prompts_txt"], self.current_title)
                write_narration_txt(self.current_scenes, self.current_project_dirs["narration_txt"], self.current_title)
            except Exception as e:  # noqa: BLE001
                self._show_error("prompts.txt / narration.txt を書き出せませんでした。", e)

        check_input_images(self.current_scenes, self.current_project_dirs["input_images"])
        self._save_current_progress()
        self.config_data["last_project_dir"] = self.current_project_dirs["base"]
        self._save_config()
        self.answer_box.delete("1.0", "end")
        self._after_scenes_changed()

        if self.analysis_complete:
            msg = f"✅  シーン分析を取り込みました（全{len(self.current_scenes)}シーン）。③で絵を用意してください。"
        else:
            msg = (f"⏳  {len(new_scenes)}シーン取り込みました（合計{len(self.current_scenes)}シーン）。"
                   "答えが途中までなので、Claude に「continue」と送り、続きを貼り付けて取り込んでください。")
        if problems:
            msg += "\n\n確認してほしい点：\n・" + "\n・".join(problems[:12])
            if len(problems) > 12:
                msg += f"\n…ほか {len(problems) - 12} 件（logs/app.log に全部あります）"
            logger.info("取り込み時の確認点:\n%s", "\n".join(problems))
            self._set_status(msg, "warning")
        else:
            self._set_status(msg, "success")

    def _show_gimmick_suggestion(self):
        if not hasattr(self, "gimmick_suggestion_label"):
            return
        suggested = next((s for s in (self.current_scenes or []) if s.get("gimmick_suggestion")), None)
        if not suggested:
            self.gimmick_suggestion_label.configure(text="")
            return
        sug = suggested["gimmick_suggestion"]
        mode_menu = {"composite": "合成（画面内に配置）", "rolling": "ローリング（転がって通過）",
                     "flash": "フラッシュ挿入（一瞬全画面）"}.get(sug.get("mode"))
        mode_short = {"composite": "合成", "rolling": "ローリング", "flash": "フラッシュ挿入"}.get(sug.get("mode"), "")
        self.gimmick_scene_var.set(str(suggested["scene_id"]))
        if mode_menu:
            self.gimmick_mode_var.set(mode_menu)
        self.gimmick_suggestion_label.configure(
            text=f"🐵  分析からの提案：シーン{suggested['scene_id']}に「{sug.get('item_hint', '')}」の実写を"
                 f"{mode_short}で登場させると効果的（理由：{sug.get('reason', '')}）")

    # ==========================================
    # レビューメモ・共通ルール
    # ==========================================

    def _save_review_notes(self):
        if not self.current_project_dirs:
            self._set_status("⚠️  先にプロジェクトを作るか開いてください。", "error")
            return
        content = self.review_notes_box.get("1.0", "end").strip()
        try:
            with open(self.current_project_dirs["review_notes"], "w", encoding="utf-8") as f:
                f.write(content)
            self._set_status("💾  レビューメモを保存しました。次にこの話をシーン分析するとき、指示文に入ります。", "success")
        except Exception as e:  # noqa: BLE001
            self._show_error("レビューメモを保存できませんでした。", e)

    def _load_review_notes(self):
        self.review_notes_box.delete("1.0", "end")
        if not self.current_project_dirs:
            return
        path = self.current_project_dirs["review_notes"]
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    self.review_notes_box.insert("1.0", f.read())
            except Exception:
                pass

    def _clear_review_notes(self):
        self.review_notes_box.delete("1.0", "end")
        self._set_status("レビューメモの欄を空にしました（保存するには「💾 この作品用に保存」を押してください）", "info")

    def _add_to_house_rules(self):
        content = self.review_notes_box.get("1.0", "end").strip()
        if not content:
            self._set_status("⚠️  共通ルールに追加する内容が入力されていません。", "error")
            return
        try:
            append_house_rule(content)
            self._refresh_house_rules_preview()
            self._set_status("⭐  今後の共通ルールに追加しました。これからのすべての話のシーン分析に入ります。", "success")
        except Exception as e:  # noqa: BLE001
            self._show_error("共通ルールに追加できませんでした。", e)

    def _refresh_house_rules_preview(self):
        rules = load_house_rules()
        if not rules:
            self.house_rules_preview_label.configure(text="（今は共通ルールは登録されていません）")
            return
        preview = rules if len(rules) <= 200 else rules[:200] + "…"
        count = rules.count("---") + 1
        self.house_rules_preview_label.configure(text=f"📖  今の共通ルール（{count}件）: {preview}")

    # ==========================================
    # ③ 絵の取り込み
    # ==========================================

    def _open_video_output_folder(self):
        if self.last_video_output_path and os.path.exists(self.last_video_output_path):
            subprocess.run(["open", "-R", self.last_video_output_path], check=False)
        elif self.current_project_dirs:
            subprocess.run(["open", self.current_project_dirs["output"]], check=False)
            self._set_status("📁  出力フォルダを開きました（まだ動画が無いかもしれません）。", "info")
        else:
            self._set_status("⚠️  先にプロジェクトを作るか開いてください。", "error")

    def _copy_text_to_clipboard(self, text):
        try:
            self.clipboard_clear()
            self.clipboard_append(text)
            self.update_idletasks()
            return True
        except Exception:
            pass
        try:
            import pyperclip
            pyperclip.copy(text)
            return True
        except Exception:
            return False

    def _work_queue_total(self):
        return len(self.current_scenes or [])

    def _build_work_queue(self):
        """まだ絵を取り込んでいないシーンを、一覧の順に並べる（常に先頭が次の対象）"""
        queue_items = []
        for scene in self.current_scenes or []:
            if not self._scene_image_path(scene):
                queue_items.append({"scene": scene, "pose_index": None, "prompt": build_image_prompt(scene),
                                    "label": f"シーン{scene.get('scene_id', '?')}"})
        return queue_items

    def _refresh_streamdeck_status(self):
        if not self.streamdeck_var.get():
            return
        q = self._build_work_queue()
        total = self._work_queue_total()
        if q:
            text = f"🎹  ON　次の対象：{q[0]['label']}（残り{len(q)}/{total}件）　⌘⇧C=コピー／⌘⇧I=取り込む"
        elif total:
            text = "🎹  ON　すべてのシーンの絵を取り込み済みです"
        else:
            text = "🎹  ON　シーン分析のあと、ここに次の対象が出ます"
        self.streamdeck_status_label.configure(text=text)

    def _streamdeck_copy_current(self):
        q = self._build_work_queue()
        if not q:
            self._set_status("🎹  まだのシーンはありません。すべて取り込み済みです。", "info")
            return
        self._copy_prompt_text(q[0]["prompt"], q[0]["label"])
        self._refresh_streamdeck_status()

    def _streamdeck_import_current(self):
        q = self._build_work_queue()
        if not q:
            self._set_status("🎹  まだのシーンはありません。", "info")
            return
        self._import_scene_image(q[0]["scene"])
        self._refresh_streamdeck_status()

    def _on_streamdeck_toggle(self):
        if self.streamdeck_var.get():
            self._start_streamdeck_listener()
        else:
            self._stop_streamdeck_listener()

    def _start_streamdeck_listener(self):
        try:
            from pynput import keyboard
        except Exception as e:  # noqa: BLE001
            self.streamdeck_var.set(False)
            self._show_error("ショートカット連携の部品（pynput）を読み込めませんでした。", e)
            return
        try:
            # キーの監視は裏の処理で動くので、画面の操作は必ず順番待ちの箱を通す
            self._streamdeck_listener = keyboard.GlobalHotKeys({
                "<cmd>+<shift>+c": lambda: self._ui(self._streamdeck_copy_current),
                "<cmd>+<shift>+i": lambda: self._ui(self._streamdeck_import_current),
            })
            self._streamdeck_listener.start()
            self._set_status("🎹  ショートカット連携をONにしました。⌘⇧C=コピー／⌘⇧I=取り込む\n"
                             "（反応しない場合は、システム設定＞プライバシーとセキュリティ＞アクセシビリティで"
                             "このアプリを許可してください）", "success")
            self._refresh_streamdeck_status()
        except Exception as e:  # noqa: BLE001
            self.streamdeck_var.set(False)
            self._streamdeck_listener = None
            self._show_error("ショートカットを登録できませんでした。アクセシビリティの許可を確認してください。", e)

    def _stop_streamdeck_listener(self):
        if self._streamdeck_listener:
            try:
                self._streamdeck_listener.stop()
            except Exception:
                pass
            self._streamdeck_listener = None
        self.streamdeck_status_label.configure(
            text="OFF（ONにすると ⌘⇧C＝次のプロンプトをコピー／⌘⇧I＝次を取り込む、が使えます）")
        self._set_status("🎹  ショートカット連携をOFFにしました。", "info")

    def _copy_prompt_text(self, text, label):
        if self._copy_text_to_clipboard(text):
            self._set_status(f"📋  {label}の絵のプロンプトをコピーしました。画像生成ツールに貼り付けてください。", "success")
        else:
            self._set_status("❌  クリップボードにコピーできませんでした。もう一度押してください。", "error")

    def _copy_scene_prompt(self, scene):
        self._copy_prompt_text(build_image_prompt(scene), f"シーン{scene.get('scene_id', '?')}")

    def _scene_image_path(self, scene, pose_index=None, kind="pose"):
        if not self.current_project_dirs:
            return None
        try:
            sid = int(scene.get("scene_id"))
        except (TypeError, ValueError):
            return None
        if pose_index is not None:
            tag = "pose" if kind == "pose" else "layer"
            filename = f"scene_{sid:02d}_{tag}_{pose_index:02d}.png"
        else:
            filename = f"scene_{sid:02d}.png"
        candidate = os.path.join(self.current_project_dirs["input_images"], filename)
        return candidate if os.path.exists(candidate) else None

    def _import_scene_image(self, scene, pose_index=None, kind="pose"):
        """保存した画像を選んで、このシーン用の名前で input_images に取り込む"""
        if not self.current_project_dirs:
            self._set_status("⚠️  先にシーン分析を取り込んでください。", "error")
            return
        try:
            sid = int(scene.get("scene_id"))
        except (TypeError, ValueError):
            self._set_status("⚠️  このシーンの番号が正しくありません。", "error")
            return
        label = f"シーン{sid}" if pose_index is None else f"シーン{sid}の{'レイヤー' if kind == 'layer' else 'ポーズ'}{pose_index}"
        downloads_dir = os.path.expanduser("~/Downloads")
        path = filedialog.askopenfilename(
            title=f"{label}の画像を選択",
            initialdir=downloads_dir if os.path.isdir(downloads_dir) else os.path.expanduser("~"),
            filetypes=[("画像ファイル", "*.png *.jpg *.jpeg *.webp"), ("すべてのファイル", "*.*")])
        if not path:
            return
        try:
            from PIL import Image as PILImage
            if pose_index is not None:
                tag = "pose" if kind == "pose" else "layer"
                filename = f"scene_{sid:02d}_{tag}_{pose_index:02d}.png"
            else:
                filename = f"scene_{sid:02d}.png"
            dest = os.path.join(self.current_project_dirs["input_images"], filename)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            PILImage.open(path).convert("RGB").save(dest, "PNG")
            if pose_index is None:
                scene["image_path"] = dest
                scene["status"] = "completed"
            self._save_current_progress()
            self._set_status(f"✅  {label}の絵を取り込みました（{os.path.basename(path)} → {filename}）", "success")
        except Exception as e:  # noqa: BLE001
            self._show_error(f"{label}の画像を取り込めませんでした。", e)
            return
        self._refresh_scene_prompt_list()
        self._refresh_project_label()

    def _refresh_scene_prompt_list(self):
        """シーン一覧（コピー・取り込みボタン付き）を描き直す"""
        if hasattr(self, "gimmick_scene_menu"):
            self._refresh_gimmick_scene_menu()
        self._refresh_streamdeck_status()
        for w in self.prompt_list_scroll.winfo_children():
            w.destroy()
        if not self.current_scenes:
            ctk.CTkLabel(self.prompt_list_scroll,
                         text="②でシーン分析を取り込むと、ここにシーンが一覧で出ます。",
                         font=ctk.CTkFont(size=11), text_color=C_TEXT_SUB, anchor="w").pack(anchor="w", padx=8, pady=8)
            return
        mood_icon = {"calm": "🌿", "joyful": "🌸", "sad": "💧", "scary": "🌑"}
        for scene in self.current_scenes:
            sid = scene.get("scene_id", "?")
            row = ctk.CTkFrame(self.prompt_list_scroll, fg_color="transparent")
            row.pack(fill="x", pady=3)
            has_image = self._scene_image_path(scene) is not None
            ctk.CTkLabel(row, text="✅" if has_image else "⬜", width=20, font=ctk.CTkFont(size=12),
                         anchor="w").pack(side="left")
            mood = scene.get("mood", "calm")
            ctk.CTkLabel(row, text=f"シーン{sid} {mood_icon.get(mood, '')}", width=82,
                         font=ctk.CTkFont(size=11, weight="bold"), text_color=C_TEXT_MAIN, anchor="w").pack(side="left")
            text = scene.get("narration") or scene.get("image_prompt", "")
            preview = text if len(text) <= 48 else text[:48] + "…"
            ctk.CTkLabel(row, text=preview, font=ctk.CTkFont(size=11), text_color=C_TEXT_SUB, anchor="w",
                         justify="left").pack(side="left", fill="x", expand=True, padx=(4, 8))
            ctk.CTkButton(row, text="📥  取り込む", width=86, height=28, corner_radius=6, fg_color=C_ACCENT_BLUE,
                          hover_color=C_ACCENT_BLUE_HOVER, font=ctk.CTkFont(size=11, weight="bold"),
                          text_color="#FFFFFF", command=lambda s=scene: self._import_scene_image(s)).pack(side="right", padx=(6, 0))
            ctk.CTkButton(row, text="📋  コピー", width=76, height=28, corner_radius=6, fg_color=C_ACCENT_PURPLE,
                          hover_color=C_ACCENT_PURPLE_HOVER, font=ctk.CTkFont(size=11, weight="bold"),
                          text_color="#FFFFFF", command=lambda s=scene: self._copy_scene_prompt(s)).pack(side="right")
            sub = []
            if scene.get("effect_type") and scene["effect_type"] != "ken_burns_only":
                sub.append(f"演出：{scene['effect_type']}")
            if scene.get("light"):
                sub.append(f"光：{scene['light']}")
            if scene.get("linger_seconds"):
                sub.append(f"余韻：{scene['linger_seconds']:g}秒")
            if sub:
                ctk.CTkLabel(self.prompt_list_scroll, text="　　　" + "　／　".join(sub)[:110],
                             font=ctk.CTkFont(size=10), text_color=C_TEXT_MUTED, anchor="w").pack(anchor="w", pady=(0, 2))

    def _refresh_gimmick_scene_menu(self):
        """実写ギミック用のシーン選択メニューを、現在のシーン一覧で更新する"""
        if not self.current_scenes:
            self.gimmick_scene_menu.configure(values=["（シーン分析後に選択可能）"])
            self.gimmick_scene_var.set("（シーン分析後に選択可能）")
            return

        ids = [str(s.get("scene_id", "?")) for s in self.current_scenes]
        self.gimmick_scene_menu.configure(values=ids)
        if self.gimmick_scene_var.get() not in ids:
            self.gimmick_scene_var.set(ids[0])

    def _pick_gimmick_item_image(self):
        """実写アイテム画像（背景透過PNG推奨）をファイル選択ダイアログで選ぶ"""
        path = filedialog.askopenfilename(
            title="実写アイテム画像を選択（背景透過PNGを推奨）",
            filetypes=[("PNG画像", "*.png"), ("画像ファイル", "*.png *.jpg *.jpeg"), ("すべてのファイル", "*.*")]
        )
        if path:
            self.gimmick_item_image_path = path
            self.gimmick_item_path_label.configure(text=os.path.basename(path), text_color=C_ACCENT_BLUE)
            self._set_status(f"📁  実写アイテム画像を選択しました: {os.path.basename(path)}", "info")

    def _apply_gimmick_item(self):
        """選択中のシーンに実写ギミック設定を保存する（progress.jsonにも反映）"""
        if not self.current_scenes or not self.current_project_dirs:
            self._set_status("⚠️  先にシーン分析を実行してください。", "error")
            return

        if not self.gimmick_item_image_path or not os.path.exists(self.gimmick_item_image_path):
            self._set_status("⚠️  先に「📁 実写アイテム画像を選ぶ」から画像を選択してください。", "error")
            return

        target_id = self.gimmick_scene_var.get()
        target_scene = next((s for s in self.current_scenes if str(s.get("scene_id")) == str(target_id)), None)
        if not target_scene:
            self._set_status("⚠️  対象シーンが見つかりませんでした。", "error")
            return

        mode_label = self.gimmick_mode_var.get()
        if "フラッシュ" in mode_label:
            mode = "flash"
        elif "ローリング" in mode_label:
            mode = "rolling"
        else:
            mode = "composite"

        try:
            pos_x = float(self.gimmick_pos_x_entry.get())
            pos_y = float(self.gimmick_pos_y_entry.get())
            scale = float(self.gimmick_scale_entry.get())
            flash_duration = float(self.gimmick_flash_duration_entry.get())
        except ValueError:
            self._set_status("⚠️  配置X・配置Y・サイズ比率・フラッシュ秒数は数値で入力してください。", "error")
            return

        direction = "right_to_left" if self.gimmick_direction_var.get() == "右→左" else "left_to_right"

        target_scene["gimmick_item"] = {
            "image_path": self.gimmick_item_image_path,
            "mode": mode,
            "position": [pos_x, pos_y],
            "scale": scale,
            "flash_duration": flash_duration,
            "direction": direction,
        }

        self._save_current_progress()

        mode_display = {"flash": "フラッシュ挿入", "rolling": "ローリング", "composite": "合成"}[mode]
        self._set_status(
            f"✅  シーン{target_id}に実写ギミック（{mode_display}）を設定しました: "
            f"{os.path.basename(self.gimmick_item_image_path)}",
            "success"
        )

    def _pick_gimmick_position_visually(self):
        """
        選択中のシーンの生成済み画像を表示し、クリックした位置を
        配置X・配置Yに反映する（例：猿が手に持つ位置をクリックで指定）。
        """
        if not self.current_scenes or not self.current_project_dirs:
            self._set_status("⚠️  先にシーン分析を実行してください。", "error")
            return

        target_id = self.gimmick_scene_var.get()
        target_scene = next((s for s in self.current_scenes if str(s.get("scene_id")) == str(target_id)), None)
        if not target_scene:
            self._set_status("⚠️  対象シーンが見つかりませんでした。", "error")
            return

        image_path = target_scene.get("image_path")
        if not image_path or not os.path.exists(image_path):
            try:
                scene_id_int = int(target_scene.get("scene_id"))
                candidate = os.path.join(
                    self.current_project_dirs["input_images"], f"scene_{scene_id_int:02d}.png"
                )
                if os.path.exists(candidate):
                    image_path = candidate
            except (TypeError, ValueError):
                image_path = None

        if not image_path or not os.path.exists(image_path):
            self._set_status(
                f"⚠️  シーン{target_id}の画像がまだありません。先に画像生成ツールで作って保存してください。",
                "error"
            )
            return

        from PIL import Image, ImageTk

        img = Image.open(image_path).convert("RGB")
        img_w, img_h = img.size
        max_w, max_h = 640, 480
        display_scale = min(max_w / img_w, max_h / img_h, 1.0)
        disp_w, disp_h = int(img_w * display_scale), int(img_h * display_scale)
        display_img = img.resize((disp_w, disp_h), Image.LANCZOS)

        picker = ctk.CTkToplevel(self)
        picker.title(f"シーン{target_id}：配置したい位置をクリック")
        picker.geometry(f"{disp_w}x{disp_h + 40}")
        picker.transient(self)
        picker.grab_set()

        ctk.CTkLabel(
            picker, text="実写アイテムを置きたい場所（例：猿の手元）をクリックしてください",
            font=ctk.CTkFont(size=12)
        ).pack(pady=(6, 4))

        import tkinter as tk
        canvas = tk.Canvas(picker, width=disp_w, height=disp_h, highlightthickness=0)
        canvas.pack()
        tk_img = ImageTk.PhotoImage(display_img)
        canvas.create_image(0, 0, anchor="nw", image=tk_img)
        canvas.image = tk_img  # ガベージコレクション対策で参照を保持

        def on_click(event):
            rel_x = max(0.0, min(1.0, event.x / disp_w))
            rel_y = max(0.0, min(1.0, event.y / disp_h))
            self.gimmick_pos_x_entry.delete(0, "end")
            self.gimmick_pos_x_entry.insert(0, f"{rel_x:.2f}")
            self.gimmick_pos_y_entry.delete(0, "end")
            self.gimmick_pos_y_entry.insert(0, f"{rel_y:.2f}")
            self._set_status(f"📍  位置を設定しました（X={rel_x:.2f}, Y={rel_y:.2f}）", "success")
            picker.destroy()

        canvas.bind("<Button-1>", on_click)

    def _clear_gimmick_item(self):
        """選択中のシーンの実写ギミック設定を解除する"""
        if not self.current_scenes:
            return
        target_id = self.gimmick_scene_var.get()
        target_scene = next((s for s in self.current_scenes if str(s.get("scene_id")) == str(target_id)), None)
        if target_scene and "gimmick_item" in target_scene:
            del target_scene["gimmick_item"]
            self._save_current_progress()
            self._set_status(f"🗑️  シーン{target_id}の実写ギミック設定を解除しました。", "info")
        else:
            self._set_status(f"シーン{target_id}には実写ギミック設定がありません。", "info")

    def _copy_kame_thumbnail_pose_prompt(self):
        """サムネ用Turtle Broポーズ生成プロンプトをコピー"""
        ok = self._copy_text_to_clipboard(KAME_THUMBNAIL_POSE_PROMPT)
        if ok:
            self._set_status(
                "📋  サムネ用ポーズのプロンプトをコピーしました。まずマスターシートも添付した上で"
                f"画像生成ツールで作り、{get_kame_dirs(1)['thumbnail_pose']} として保存してください。",
                "success"
            )
        else:
            self._set_status("❌  クリップボードへのコピーに失敗しました。", "error")

    def _pick_thumbnail_main_image(self):
        """サムネの土台となるメイン絵（各話のワンシーン）を選択する"""
        path = filedialog.askopenfilename(
            title="サムネの土台にするメイン絵を選択",
            filetypes=[("画像ファイル", "*.png *.jpg *.jpeg"), ("すべてのファイル", "*.*")]
        )
        if path:
            self.thumb_main_image_path = path
            self.thumb_main_path_label.configure(text=os.path.basename(path), text_color=C_ACCENT_BLUE)
            self._set_status(f"📁  メイン絵を選択しました: {os.path.basename(path)}", "info")

    def _on_generate_thumbnail(self):
        """メイン絵の隅にTurtle Broポーズを合成してサムネイルを生成する"""
        if not self.thumb_main_image_path or not os.path.exists(self.thumb_main_image_path):
            self._set_status("⚠️  先に「📁 メイン絵を選ぶ」から画像を選択してください。", "error")
            return

        kame_pose_path = get_kame_dirs(1)["thumbnail_pose"]
        if not os.path.exists(kame_pose_path):
            self._set_status(
                f"⚠️  サムネ用のTurtle Broポーズ画像がまだありません: {kame_pose_path}\n"
                f"先に「📋 サムネ用ポーズのプロンプトをコピー」から作成・保存してください。",
                "error"
            )
            return

        corner_map = {
            "右下": "bottom_right", "左下": "bottom_left",
            "右上": "top_right", "左上": "top_left",
        }
        corner = corner_map.get(self.thumb_corner_var.get(), "bottom_right")

        try:
            scale = float(self.thumb_scale_entry.get())
        except ValueError:
            self._set_status("⚠️  サイズ比率は数値で入力してください。", "error")
            return

        if self.current_project_dirs:
            output_dir = self.current_project_dirs["output"]
        else:
            output_dir = os.path.join(KAME_DIR, "thumbnails")
            os.makedirs(output_dir, exist_ok=True)
        output_path = os.path.join(output_dir, "thumbnail.png")

        try:
            composite_kame_thumbnail(
                self.thumb_main_image_path, kame_pose_path, output_path,
                corner=corner, scale=scale
            )
        except Exception as e:
            self._set_status(f"❌  サムネイルの合成に失敗しました: {e}", "error")
            return

        self._set_status(f"✅  サムネイルを生成しました: {output_path}", "success")

    def _open_thumbnail_output_folder(self):
        """サムネイルの出力フォルダを開く"""
        if self.current_project_dirs:
            output_dir = self.current_project_dirs["output"]
        else:
            output_dir = os.path.join(KAME_DIR, "thumbnails")
            os.makedirs(output_dir, exist_ok=True)
        try:
            import subprocess
            subprocess.run(["open", output_dir], check=False)
            self._set_status(f"📁  フォルダを開きました: {output_dir}", "info")
        except Exception as e:
            self._set_status(f"❌  フォルダを開けませんでした: {e}", "error")

    def _copy_kame_master_prompt(self):
        """マスターキャラクターシート生成用プロンプトをコピー"""
        ok = self._copy_text_to_clipboard(KAME_MASTER_PROMPT)
        if ok:
            self._set_status(
                "📋  マスターシート用プロンプトをコピーしました。画像生成ツールで作ったら、"
                f"{get_kame_dirs(1)['master_ref']} として保存してください。",
                "success"
            )
        else:
            self._set_status("❌  クリップボードへのコピーに失敗しました。", "error")

    def _open_kame_ref_folder(self):
        """Turtle Broの参照画像保存先フォルダ（全セット共通）を開く"""
        dirs = get_kame_dirs(self.kame_set_var.get() if hasattr(self, "kame_set_var") else 1)
        try:
            import subprocess
            subprocess.run(["open", dirs["ref_images"]], check=False)
            self._set_status(f"📁  フォルダを開きました: {dirs['ref_images']}", "info")
        except Exception as e:
            self._set_status(f"❌  フォルダを開けませんでした: {e}", "error")

    def _open_kame_set_folder(self):
        """現在選択中のセットの画像フォルダ（sets/setNN）を開く"""
        set_number = self.kame_set_var.get()
        dirs = get_kame_dirs(set_number)
        try:
            import subprocess
            subprocess.run(["open", dirs["set_base"]], check=False)
            self._set_status(f"📁  セット{set_number}のフォルダを開きました: {dirs['set_base']}", "info")
        except Exception as e:
            self._set_status(f"❌  フォルダを開けませんでした: {e}", "error")

    def _on_generate_kame_frames(self):
        """選択中のセット番号・コマ数で、Turtle Broの冒頭・最後のコマプロンプトを生成する"""
        try:
            set_number = int(self.kame_set_var.get())
            num_frames = int(self.kame_frames_var.get())
        except Exception:
            self._set_status("⚠️  セット番号・コマ数の指定が不正です。", "error")
            return

        dirs = get_kame_dirs(set_number)
        intro_frames = generate_kame_frame_prompts("intro", num_frames, dirs)
        outro_frames = generate_kame_frame_prompts("outro", num_frames, dirs)

        write_kame_prompts_txt(intro_frames, outro_frames, dirs["prompts_txt"], dirs)

        try:
            with open(dirs["progress_json"], "w", encoding="utf-8") as f:
                json.dump(
                    {"set_number": set_number, "num_frames": num_frames,
                     "intro_frames": intro_frames, "outro_frames": outro_frames},
                    f, ensure_ascii=False, indent=2
                )
        except Exception:
            pass

        self.current_kame_intro_frames = intro_frames
        self.current_kame_outro_frames = outro_frames
        self.current_kame_dirs = dirs

        self._refresh_kame_frame_list()

        self._set_status(
            f"✅  セット{set_number}のコマプロンプトを生成しました（冒頭{num_frames}コマ・最後{num_frames}コマ）。\n"
            f"prompts.txt: {dirs['prompts_txt']}\n"
            f"まず {dirs['master_ref']} を画像生成ツールに参照画像として添付してから、下の一覧のプロンプトを貼り付けてください。",
            "success"
        )

    def _copy_kame_frame_prompt(self, frame):
        """1コマ分のプロンプトをクリップボードにコピーする（参照画像の添付案内つき）"""
        ok = self._copy_text_to_clipboard(frame["image_prompt"])
        if ok:
            self._set_status(
                f"📋  {frame['scene_id']} のプロンプトをコピーしました。\n"
                f"⚠️  先に {frame['ref_image']} を画像生成ツールに参照画像として添付してから貼り付けてください。",
                "success"
            )
        else:
            self._set_status("❌  クリップボードへのコピーに失敗しました。", "error")

    def _open_kame_frame_ref_image(self, frame):
        """コマの参照画像（マスターシート）をFinderで表示する"""
        ref_path = frame["ref_image"]
        try:
            import subprocess
            if os.path.exists(ref_path):
                subprocess.run(["open", "-R", ref_path], check=False)
                self._set_status(f"📁  参照画像を表示しました: {ref_path}", "info")
            else:
                self._set_status(
                    f"⚠️  参照画像がまだありません: {ref_path}\n"
                    f"先に「📋 マスターシートのプロンプトをコピー」から作成・保存してください。",
                    "warning"
                )
        except Exception as e:
            self._set_status(f"❌  参照画像を開けませんでした: {e}", "error")

    def _refresh_kame_frame_list(self):
        """コマプロンプト一覧（コピー・参照画像ボタン付き）を再描画する"""
        for w in self.kame_frame_list_scroll.winfo_children():
            w.destroy()

        intro_frames = self.current_kame_intro_frames
        outro_frames = self.current_kame_outro_frames

        if not intro_frames and not outro_frames:
            ctk.CTkLabel(
                self.kame_frame_list_scroll,
                text="「🎞️ このセットのコマプロンプトを生成する」を押すと、ここに\n"
                     "冒頭・最後のコマ一覧が表示されます。",
                font=ctk.CTkFont(size=11),
                text_color=C_TEXT_SUB,
                anchor="w",
                justify="left"
            ).pack(anchor="w", padx=8, pady=8)
            return

        for label, frames in (("── 冒頭シーン（intro） ──", intro_frames), ("── 最後のシーン（outro） ──", outro_frames)):
            if not frames:
                continue
            ctk.CTkLabel(
                self.kame_frame_list_scroll,
                text=label,
                font=ctk.CTkFont(size=11, weight="bold"),
                text_color=C_TEXT_SUB,
                anchor="w"
            ).pack(anchor="w", padx=4, pady=(6, 2))

            for frame in frames:
                row = ctk.CTkFrame(self.kame_frame_list_scroll, fg_color="transparent")
                row.pack(fill="x", pady=3)

                ctk.CTkLabel(
                    row,
                    text=f"コマ{frame['frame_number']:02d}",
                    width=64,
                    font=ctk.CTkFont(size=11, weight="bold"),
                    text_color=C_TEXT_MAIN,
                    anchor="w"
                ).pack(side="left")

                ctk.CTkButton(
                    row,
                    text="📁  参照画像",
                    width=90,
                    height=28,
                    corner_radius=6,
                    fg_color="#4A5568",
                    hover_color="#2D3748",
                    font=ctk.CTkFont(size=11),
                    text_color="#FFFFFF",
                    command=lambda f=frame: self._open_kame_frame_ref_image(f)
                ).pack(side="right", padx=(6, 0))

                ctk.CTkButton(
                    row,
                    text="📋  コピー",
                    width=76,
                    height=28,
                    corner_radius=6,
                    fg_color=C_ACCENT_PURPLE,
                    hover_color=C_ACCENT_PURPLE_HOVER,
                    font=ctk.CTkFont(size=11, weight="bold"),
                    text_color="#FFFFFF",
                    command=lambda f=frame: self._copy_kame_frame_prompt(f)
                ).pack(side="right")

    def _open_input_images_folder(self):
        if not self.current_project_dirs:
            self._set_status("⚠️  先にシーン分析を実行してください", "error")
            return
        folder = self.current_project_dirs["input_images"]
        try:
            import subprocess
            subprocess.run(["open", folder], check=False)
            self._set_status(f"📁  画像フォルダを開きました: {folder}", "info")
        except Exception as e:
            self._set_status(f"❌  フォルダを開けませんでした: {e}", "error")


    def _on_check_images(self):
        if not self.current_scenes or not self.current_project_dirs:
            self._set_status("⚠️  先にシーン分析を取り込んでください。", "error")
            return
        found, missing = check_input_images(self.current_scenes, self.current_project_dirs["input_images"])
        self._save_current_progress()
        total = len(self.current_scenes)
        self.progress.set(len(found) / total if total else 0)
        self._refresh_project_label()
        if missing:
            self._set_status(f"🔍  絵の確認：{len(found)}/{total}枚そろっています。\nまだのシーン：{missing}", "warning")
        else:
            self._set_status(f"✅  絵の確認：全{total}枚そろっています。「動画を合成する」に進めます。", "success")

    # ==========================================
    # 動画の合成（裏の処理。画面の更新は self._ui() 経由）
    # ==========================================

    def _on_assemble_video(self):
        if not self.current_scenes or not self.current_project_dirs:
            self._set_status("⚠️  先にシーン分析を取り込んでください。", "error")
            return
        found, missing = check_input_images(self.current_scenes, self.current_project_dirs["input_images"])
        if not found:
            self._set_status("⚠️  取り込んだ絵が1枚もありません。③の一覧から絵を取り込んでください。", "error")
            return
        if missing:
            if not messagebox.askyesno("絵が足りません",
                                       f"{len(missing)}シーン分の絵がありません：{missing}\n\n"
                                       f"そろっている{len(found)}枚だけで動画を作りますか？"):
                self._set_status("動画の合成をやめました。", "info")
                return

        transition = {"クロスフェード": "crossfade", "ディップ・トゥ・ブラック": "fade_black",
                      "なし（カット）": "none"}.get(self.transition_var.get(), "crossfade")
        cut_style = {"オフ（1カットのみ）": "off", "2カット（全景＋アップ）": "duo",
                     "パラパラ漫画（高速カット）": "flipbook"}.get(self.cut_style_var.get(), "off")
        settings = dict(
            transition=transition, cut_style=cut_style,
            flipbook_cut_seconds=float(self.flipbook_speed_var.get()),
            flipbook_jitter_px=float(self.flipbook_jitter_var.get()),
            flipbook_crop_scale=float(self.flipbook_crop_var.get()),
        )
        title = (self.current_title or "").strip() or "untitled"
        safe = re.sub(r'[\\/:*?"<>|]', "_", title)
        output_path = os.path.join(self.current_project_dirs["output"], f"{safe}_完成.mp4")
        scenes = [s for s in self.current_scenes if s.get("image_path") and os.path.exists(s["image_path"])]

        self.assemble_video_btn.configure(state="disabled", text="🔄  動画を合成中…")
        self.progress.set(0)
        self._set_status("🔄  動画を合成しています…（シーンが多いと数分かかります）", "info")
        threading.Thread(target=self._run_assemble_video_worker, args=(scenes, output_path, settings),
                         daemon=True).start()

    def _run_assemble_video_worker(self, scenes, output_path, settings):
        try:
            def progress_cb(done, total):
                self._ui(self._update_video_progress, done, total)
            assemble_video(scenes, output_path, progress_callback=progress_cb, **settings)
            self._ui(self._on_assemble_video_done, output_path, len(scenes))
        except Exception as e:  # noqa: BLE001
            detail = traceback.format_exc()
            self._ui(self._on_assemble_video_error, e, detail)

    def _update_video_progress(self, done, total):
        self.progress.set(done / total if total else 0)
        self._set_status(f"🔄  動画を合成中…（{done}/{total}シーン）", "info")

    def _on_assemble_video_done(self, output_path, scene_count):
        self.assemble_video_btn.configure(state="normal", text="🎬  動画を合成する")
        self.progress.set(1.0)
        self.last_video_output_path = output_path
        logger.info("動画を書き出しました: %s", output_path)
        self._set_status(f"✅  動画ができました（{scene_count}シーン）。\n保存先：{output_path}", "success")

    def _on_assemble_video_error(self, exc, detail):
        self.assemble_video_btn.configure(state="normal", text="🎬  動画を合成する")
        self.progress.set(0)
        self._show_error("動画を合成できませんでした。", exc, detail=detail)

    # ==========================================
    # 設定の保存・復元（APIキーは扱わない）
    # ==========================================

    def _load_config(self):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            self.config_data = data if isinstance(data, dict) else {}
        except Exception:
            self.config_data = {}
        if "scene_count" in self.config_data:
            try:
                self.count_slider.set(int(self.config_data["scene_count"]))
                self._on_slider(self.count_slider.get())
            except Exception:
                pass

    def _save_config(self):
        try:
            os.makedirs(BASE_DIR, exist_ok=True)
            self.config_data["scene_count"] = int(round(self.count_slider.get()))
            self.config_data["app_version"] = APP_VERSION
            with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump(self.config_data, f, ensure_ascii=False, indent=2)
        except Exception as e:  # noqa: BLE001
            logger.warning("設定を保存できませんでした: %s", e)

    def _on_close(self):
        try:
            self._save_current_progress()
            self._save_config()
            if self._streamdeck_listener:
                self._streamdeck_listener.stop()
        except Exception:
            pass
        logger.info("終了しました")
        self.destroy()

    # ==========================================
    # ステータス表示
    # ==========================================

    def _copy_status(self):
        text = self.status_label.cget("text")
        if text and self._copy_text_to_clipboard(text):
            self.copy_status_btn.configure(text="✅  コピー済")
            self.after(1500, lambda: self.copy_status_btn.configure(text="📋  全文をコピー"))

    def _set_status(self, text, level="info"):
        colors = {"info": C_TEXT_SUB, "success": C_SUCCESS, "warning": C_WARNING, "error": C_ERROR}
        self.status_label.configure(text=text, text_color=colors.get(level, C_TEXT_SUB))
        if level in ("warning", "error"):
            logger.info("[%s] %s", level, text)


# ==========================================
# 起動
# ==========================================
def main():
    def _excepthook(exc_type, exc_value, exc_tb):
        logger.error("止まるエラー:\n%s", "".join(traceback.format_exception(exc_type, exc_value, exc_tb)))
        sys.__excepthook__(exc_type, exc_value, exc_tb)
    sys.excepthook = _excepthook
    os.makedirs(PROJECTS_DIR, exist_ok=True)
    ctk.set_appearance_mode("light")
    ctk.set_default_color_theme("blue")
    app = WatercolorApp()
    app.mainloop()


if __name__ == "__main__":
    main()
