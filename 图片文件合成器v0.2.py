# -*- coding: utf-8 -*-
"""
图片文件合成器 v0.2
==================
把一个图片(JPG/PNG)与一个"任意文件"合成为一个 .jpg 双格式文件:

  · 后缀保持 .jpg  -> 手机相册 / 看图软件正常显示图片
  · 把后缀改成【原文件扩展名】 -> 可正常使用内嵌的那份文件内容

v0.2 新增:批量处理能力
  · 一次选择多张图片 + 多个文件,自动配对批量合成
  · 五种配对模式:同名配对 / 顺序配对 / 一图配多文件 / 多图配一文件 / 全组合
  · 输出目录可在界面中修改
  · 批量完成后显示汇总(成功/失败明细)

v0.1 保留:文本内嵌在文件开头(JPEG COM 注释段 / PNG tEXt 块),改名后立即可读;
        二进制文件追加在图片末尾并带标记,可用"提取内嵌文件"还原;
        可选压缩(质量滑块)。
"""

import io
import os
import re
import zlib
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

try:
    from PIL import Image, ImageTk
    HAS_PIL = True
except Exception:
    HAS_PIL = False

# 默认产物保存目录:脚本所在目录(可在界面中修改)
OUTPUT_DIR = os.path.dirname(os.path.abspath(__file__)) or r"F:\1\爬取b站内容skill"

# 内嵌文本的起止 / 元信息 / 二进制标记
MD_EMBED_START = b"<!-- __MD_EMBEDDED_START__ -->"
MD_EMBED_END = b"<!-- __MD_EMBEDDED_END__ -->"
META_START = b"<!-- __FILE_META_START__ -->"
META_END = b"<!-- __FILE_META_END__ -->"
BIN_HEADER = b"<!-- __BINARY_CONTENT_START__ -->"

# 常见文本类扩展名(命中则按文本处理)
TEXT_EXTS = {
    ".md", ".markdown", ".txt", ".text", ".json", ".csv", ".tsv",
    ".xml", ".html", ".htm", ".yaml", ".yml", ".toml", ".ini", ".cfg",
    ".conf", ".properties", ".env", ".gitignore", ".nfo", ".log",
    ".py", ".js", ".ts", ".jsx", ".tsx", ".css", ".scss", ".less",
    ".sql", ".sh", ".bat", ".ps1", ".java", ".c", ".cpp", ".h", ".go",
    ".rs", ".php", ".rb", ".lua", ".r", ".tex", ".ipynb",
    ".srt", ".vtt", ".ass", ".lrc", ".sub",
}

# 批量配对模式
PAIR_MODES = [
    "同名配对(图片与文件主名相同)",
    "顺序配对(按添加顺序一一对应)",
    "一张图片 × 每个文件",
    "每张图片 × 一个文件",
    "全组合(每张图片 × 每个文件)",
]


# ---------------------------------------------------------------- 核心逻辑
def read_image_data(image_path):
    """读取图片,兼容 JPEG / PNG,截断到图片数据结束位置。返回 (干净图片字节, 格式名)。"""
    with open(image_path, "rb") as f:
        data = f.read()

    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        iend = data.find(b"\x00\x00\x00\x00IEND\xae\x42\x60\x82")
        if iend == -1:
            raise ValueError("PNG 图片缺少结束标记(IEND),文件可能已损坏。")
        return data[:iend + 12], "PNG"

    start = data.find(b"\xff\xd8\xff")
    if start == -1:
        start = data.find(b"\xff\xd8")
    if start != -1:
        eoi = data.rfind(b"\xff\xd9")
        if eoi == -1 or eoi < start:
            raise ValueError("所选图片不是有效的 JPEG 文件(缺少结束标记 FF D9)")
        return data[start:eoi + 2], "JPEG"

    raise ValueError(
        "所选图片不是有效的 JPEG / PNG 文件(未识别到图片文件头)。\n"
        "请确认选择的是 .jpg 或 .png 图片。"
    )


def compress_to_jpeg(raw_bytes, quality):
    """用 Pillow 把图片重新编码为 JPEG(可调质量),用于减小文件体积。"""
    img = Image.open(io.BytesIO(raw_bytes))
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGB")
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=quality, optimize=True)
    return buf.getvalue()


def embed_text_in_jpeg(jpeg_bytes, blob):
    """把内嵌文本以 COM 注释段(FF FE)插到 JPEG 的 SOI 之后、像素数据之前。"""
    if not jpeg_bytes.startswith(b"\xff\xd8"):
        raise ValueError("JPEG 图片结构无效(缺少 SOI 文件头)。")
    segs = []
    rest = blob
    max_len = 65533  # 单个 COM 段最多容纳 65535-2 字节数据
    while rest:
        part, rest = rest[:max_len], rest[max_len:]
        segs.append(b"\xff\xfe" + (len(part) + 2).to_bytes(2, "big") + part)
    return jpeg_bytes[:2] + b"".join(segs) + jpeg_bytes[2:]


def embed_text_in_png(png_bytes, blob):
    """把内嵌文本以 tEXt 文本块插到 PNG 的 IHDR 之后。"""
    if not png_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("PNG 图片结构无效(缺少文件签名)。")
    data = b"markdown\x00" + blob
    body = len(data).to_bytes(4, "big") + b"tEXt" + data
    crc = (zlib.crc32(body[4:]) & 0xFFFFFFFF).to_bytes(4, "big")
    chunk = body + crc
    return png_bytes[:33] + chunk + png_bytes[33:]


def detect_file_kind(path):
    """识别文件是文本还是二进制。返回 ('text'|'binary', 扩展名)。"""
    ext = os.path.splitext(path)[1].lower()
    with open(path, "rb") as f:
        head = f.read(2048)
    if ext in TEXT_EXTS:
        return "text", ext
    if b"\x00" in head:
        return "binary", ext
    try:
        head.decode("utf-8")
        return "text", ext
    except UnicodeDecodeError:
        try:
            head.decode("gbk")
            return "text", ext
        except UnicodeDecodeError:
            return "binary", ext


def normalize_text_to_utf8(raw):
    """把文本文件内容统一转成 UTF-8 字节(便于 AI 读取)。"""
    for enc in ("utf-8-sig", "utf-16", "gbk"):
        try:
            return raw.decode(enc).encode("utf-8")
        except (UnicodeDecodeError,):
            continue
    return raw


def combine(image_path, file_path, output_path, compress=False, quality=70):
    """把图片与任意文件合成为一个 .jpg 双格式文件。

    返回 (图片部分字节数, 总字节数, 原文件名, 类型text/binary, 格式描述, 源文件大小)。
    """
    with open(image_path, "rb") as f:
        raw = f.read()
    src_size = len(raw)

    with open(file_path, "rb") as f:
        file_bytes = f.read()
    orig_name = os.path.basename(file_path)
    kind, _ext = detect_file_kind(file_path)

    if kind == "text":
        content = normalize_text_to_utf8(file_bytes)
        blob = (
            MD_EMBED_START + b"\n" + content + b"\n" + MD_EMBED_END +
            b"\n" + META_START + b"\n" +
            b"name=" + orig_name.encode("utf-8") + b"\n" +
            b"type=text\n" + META_END
        )
    else:
        blob = None

    def build_bin_tail():
        header = (
            BIN_HEADER + b"\n" +
            b"name=" + orig_name.encode("utf-8") + b"\n" +
            b"type=binary\n" +
            b"size=" + str(len(file_bytes)).encode("utf-8") + b"\n"
        )
        return header + file_bytes

    if compress:
        if not HAS_PIL:
            raise RuntimeError("未安装 Pillow,无法使用压缩功能。请取消勾选压缩后重试。")
        jpeg = compress_to_jpeg(raw, quality)
        out_data = embed_text_in_jpeg(jpeg, blob) if kind == "text" else jpeg + build_bin_tail()
        fmt = "JPEG(已压缩)"
    else:
        if raw.startswith(b"\x89PNG\r\n\x1a\n"):
            iend = raw.find(b"\x00\x00\x00\x00IEND\xae\x42\x60\x82")
            if iend == -1:
                raise ValueError("PNG 图片缺少结束标记(IEND),文件可能已损坏。")
            clean = raw[:iend + 12]
            out_data = embed_text_in_png(clean, blob) if kind == "text" else clean + build_bin_tail()
            fmt = "PNG"
        else:
            jpeg, _ = read_image_data(image_path)
            out_data = embed_text_in_jpeg(jpeg, blob) if kind == "text" else jpeg + build_bin_tail()
            fmt = "JPEG"

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    with open(output_path, "wb") as f:
        f.write(out_data)

    return len(out_data) - len(file_bytes), len(out_data), orig_name, kind, fmt, src_size


def verify_image(path):
    """用 Pillow 验证合成后的文件仍能被当作图片正常打开。"""
    if not HAS_PIL:
        return True
    try:
        with Image.open(path) as img:
            img.load()
        return True
    except Exception:
        return False


def extract_file(path):
    """从合成文件中提取内嵌的原文件。返回 (原文件名, 内容字节) 或 None。"""
    with open(path, "rb") as f:
        data = f.read()

    # ---- 文本内嵌:JPEG COM 段 / PNG tEXt 块 ----
    comments = []
    if data.startswith(b"\xff\xd8"):
        i = 2
        while i + 4 <= len(data):
            if data[i] != 0xFF or data[i + 1] != 0xFE:
                break
            ln = int.from_bytes(data[i + 2:i + 4], "big")
            comments.append(data[i + 4:i + 4 + ln - 2])
            i += ln + 2
    elif data.startswith(b"\x89PNG\r\n\x1a\n"):
        pos = 8
        while pos + 8 <= len(data):
            ln = int.from_bytes(data[pos:pos + 4], "big")
            typ = data[pos + 4:pos + 8]
            if typ == b"tEXt":
                d = data[pos + 8:pos + 8 + ln]
                if d.startswith(b"markdown\x00"):
                    comments.append(d[9:])
            if typ == b"IEND":
                break
            pos += 12 + ln

    joined = b"".join(comments)
    s = joined.find(MD_EMBED_START)
    e = joined.find(MD_EMBED_END)
    if s != -1 and e != -1 and e > s:
        content = joined[s + len(MD_EMBED_START):e]
        # 去掉内嵌时添加的前后各一个换行,还原原始内容
        if content.startswith(b"\n"):
            content = content[1:]
        if content.endswith(b"\n"):
            content = content[:-1]
        m = re.search(rb"name=([^\r\n]+)", joined)
        name = m.group(1).decode("utf-8", "replace") if m else "extracted.txt"
        return name, content

    # ---- 二进制内嵌:末尾追加,按标记定位 ----
    pos = data.find(BIN_HEADER)
    if pos != -1:
        rest = data[pos + len(BIN_HEADER):]
        if rest.startswith(b"\n"):
            rest = rest[1:]
        parts = rest.split(b"\n", 3)  # name=、type=、size=、内容(可能含换行)
        if len(parts) == 4 and parts[0].startswith(b"name="):
            name = parts[0][5:].decode("utf-8", "replace")
            return name, parts[3]

    return None


# ---------------------------------------------------------------- 批量逻辑
def build_pairs(images, files, mode_index):
    """按配对模式生成 (图片, 文件) 列表。返回 (配对列表, 未配对提示列表)。"""
    pairs, notes = [], []
    if not images or not files:
        return pairs, ["请至少选择一张图片和一个文件。"]

    if mode_index == 0:  # 同名配对
        file_map = {}
        for f in files:
            file_map.setdefault(os.path.splitext(os.path.basename(f))[0].casefold(), []).append(f)
        used = set()
        for img in images:
            stem = os.path.splitext(os.path.basename(img))[0].casefold()
            if stem in file_map:
                f = file_map[stem].pop(0)
                used.add(f)
                pairs.append((img, f))
            else:
                notes.append(f"图片未找到同名文件:{os.path.basename(img)}")
        for f in files:
            if f not in used:
                notes.append(f"文件未找到同名图片:{os.path.basename(f)}")

    elif mode_index == 1:  # 顺序配对
        for img, f in zip(images, files):
            pairs.append((img, f))
        if len(images) != len(files):
            notes.append(f"数量不一致(图片 {len(images)} 个,文件 {len(files)} 个),"
                         f"仅配对前 {min(len(images), len(files))} 组。")

    elif mode_index == 2:  # 一张图片 × 每个文件
        if len(images) > 1:
            notes.append(f"选择了 {len(images)} 张图片,仅使用第一张:{os.path.basename(images[0])}")
        for f in files:
            pairs.append((images[0], f))

    elif mode_index == 3:  # 每张图片 × 一个文件
        if len(files) > 1:
            notes.append(f"选择了 {len(files)} 个文件,仅使用第一个:{os.path.basename(files[0])}")
        for img in images:
            pairs.append((img, files[0]))

    else:  # 全组合
        for img in images:
            for f in files:
                pairs.append((img, f))

    return pairs, notes


def unique_path(path):
    """若目标文件已存在,自动追加 (1)、(2)…后缀,避免覆盖。返回不冲突的路径。"""
    if not os.path.exists(path):
        return path
    base, ext = os.path.splitext(path)
    n = 1
    while os.path.exists(f"{base}({n}){ext}"):
        n += 1
    return f"{base}({n}){ext}"


def combine_batch(pairs, output_dir, compress, quality,
                  cartesian=False, on_progress=None):
    """批量合成。返回 (结果列表, 失败列表)。

    结果项:(输出路径, 内嵌文件名, 类型);失败项:(图片, 文件, 错误信息)。
    on_progress(已完成数, 总数, 描述) 用于界面进度回调。
    """
    results, failures = [], []
    total = len(pairs)
    for idx, (img, f) in enumerate(pairs, 1):
        img_stem = os.path.splitext(os.path.basename(img))[0]
        file_stem = os.path.splitext(os.path.basename(f))[0]
        # 全组合模式下用"图名_文件名"区分;其余用文件名
        base = f"{img_stem}_{file_stem}" if cartesian else file_stem
        out = os.path.join(output_dir, base + "_combined.jpg")
        out = unique_path(out)
        try:
            combine(img, f, out, compress=compress, quality=quality)
            kind, _ = detect_file_kind(f)
            results.append((out, os.path.basename(f), kind))
        except Exception as e:
            failures.append((img, f, str(e)))
        if on_progress:
            on_progress(idx, total, os.path.basename(out))
    return results, failures


# ---------------------------------------------------------------- 图形界面
class App:
    def __init__(self, root):
        self.root = root
        root.title("图片文件合成器 v0.2")
        root.resizable(False, False)

        pad = {"padx": 8, "pady": 4}
        main = ttk.Frame(root, padding=12)
        main.grid(row=0, column=0, sticky="nsew")

        # ---- 选项卡:单个合成 / 批量合成 ----
        nb = ttk.Notebook(main)
        nb.grid(row=0, column=0, columnspan=3, sticky="ew")
        tab_single = ttk.Frame(nb, padding=8)
        tab_batch = ttk.Frame(nb, padding=8)
        nb.add(tab_single, text="单个合成")
        nb.add(tab_batch, text="批量合成")
        self.nb = nb

        self._build_single_tab(tab_single, pad)
        self._build_batch_tab(tab_batch, pad)

        # ---- 公共:输出目录 ----
        ttk.Separator(main).grid(row=1, column=0, columnspan=3, sticky="ew", pady=6)
        ttk.Label(main, text="输出目录:").grid(row=2, column=0, sticky="w", **pad)
        self.outdir_var = tk.StringVar(value=OUTPUT_DIR)
        ttk.Entry(main, textvariable=self.outdir_var, width=46).grid(row=2, column=1, **pad)
        ttk.Button(main, text="浏览…", command=self.pick_outdir).grid(row=2, column=2, **pad)

        # ---- 公共:压缩选项 ----
        self.compress_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            main, text="压缩图片以减小文件大小(会降低清晰度)",
            variable=self.compress_var, command=self.toggle_quality,
        ).grid(row=3, column=0, columnspan=3, sticky="w", **pad)

        self.quality_var = tk.IntVar(value=70)
        self.quality_scale = ttk.Scale(
            main, from_=10, to=100, variable=self.quality_var,
            command=lambda _v: self.quality_label.config(text=f"图片质量:{self.quality_var.get()}"),
        )
        self.quality_label = ttk.Label(main, text=f"图片质量:{self.quality_var.get()}", width=12)
        ttk.Label(main, text="  ← 低质量/小体积 ", foreground="#888888").grid(
            row=4, column=0, sticky="e", **pad)
        self.quality_scale.grid(row=4, column=1, sticky="ew", padx=8, pady=2)
        self.quality_label.grid(row=4, column=2, sticky="w", **pad)

        # ---- 公共:操作按钮 ----
        ttk.Button(main, text="开始合成(当前选项卡)", command=self.do_combine).grid(
            row=5, column=0, columnspan=3, sticky="ew", padx=8, pady=6)
        ttk.Button(main, text="提取内嵌文件(解包)…", command=self.do_extract).grid(
            row=6, column=0, columnspan=3, sticky="ew", padx=8, pady=2)

        self.status_var = tk.StringVar(value="请选择图片与文件(单个或批量)。")
        ttk.Label(main, textvariable=self.status_var, foreground="#2a6df4").grid(
            row=7, column=0, columnspan=3, sticky="w", **pad)

    # ---------------- 单个合成选项卡 ----------------
    def _build_single_tab(self, tab, pad):
        ttk.Label(
            tab,
            text=(
                "把一个图片(JPG/PNG)与一个任意文件合成 .jpg 双格式文件:\n"
                "· 后缀改回原文件扩展名即可使用内嵌内容\n"
                "· 支持文本(md/txt/json/csv/代码/字幕等)与二进制文件(可提取还原)"
            ),
            foreground="#555555",
        ).grid(row=0, column=0, columnspan=3, sticky="w", **pad)

        ttk.Label(tab, text="图片(JPG/PNG):").grid(row=1, column=0, sticky="w", **pad)
        self.jpg_var = tk.StringVar()
        ttk.Entry(tab, textvariable=self.jpg_var, width=44).grid(row=1, column=1, **pad)
        ttk.Button(tab, text="选择…", command=self.pick_jpg).grid(row=1, column=2, **pad)

        ttk.Label(tab, text="文件(任意类型):").grid(row=2, column=0, sticky="w", **pad)
        self.file_var = tk.StringVar()
        ttk.Entry(tab, textvariable=self.file_var, width=44).grid(row=2, column=1, **pad)
        ttk.Button(tab, text="选择…", command=self.pick_file).grid(row=2, column=2, **pad)
        self.file_info_var = tk.StringVar(value="(未选择文件)")
        ttk.Label(tab, textvariable=self.file_info_var, foreground="#2a6df4").grid(
            row=3, column=0, columnspan=3, sticky="w", **pad)

        self.preview = ttk.Label(tab, text="(选中图片后此处显示预览)",
                                 anchor="center", relief="groove",
                                 width=44, background="#f0f0f0")
        self.preview.grid(row=4, column=0, columnspan=3, sticky="ew", pady=8)
        self._photo = None

        ttk.Label(tab, text="输出文件名:").grid(row=5, column=0, sticky="w", **pad)
        self.name_var = tk.StringVar()
        ttk.Entry(tab, textvariable=self.name_var, width=44).grid(row=5, column=1, **pad)
        ttk.Label(tab, text=".jpg", foreground="#888888").grid(row=5, column=2, sticky="w", **pad)

        self.file_var.trace_add("write", self.on_file_changed)

    # ---------------- 批量合成选项卡 ----------------
    def _build_batch_tab(self, tab, pad):
        ttk.Label(
            tab,
            text=(
                "批量:选择多张图片与多个文件,按配对模式自动批量合成。\n"
                "输出文件名自动取自内嵌文件名(重名自动加序号)。"
            ),
            foreground="#555555",
        ).grid(row=0, column=0, columnspan=2, sticky="w", **pad)

        # 图片列表
        img_frame = ttk.LabelFrame(tab, text="图片列表(JPG/PNG)", padding=4)
        img_frame.grid(row=1, column=0, sticky="nsew", padx=4, pady=4)
        self.img_list = tk.Listbox(img_frame, width=36, height=8, selectmode=tk.EXTENDED)
        self.img_list.pack(side=tk.LEFT, fill=tk.BOTH)
        img_btns = ttk.Frame(img_frame)
        img_btns.pack(side=tk.RIGHT, fill=tk.Y, padx=4)
        ttk.Button(img_btns, text="添加图片…", command=self.add_images).pack(fill=tk.X, pady=2)
        ttk.Button(img_btns, text="移除选中", command=lambda: self.remove_selected(self.img_list)).pack(fill=tk.X, pady=2)
        ttk.Button(img_btns, text="清空", command=lambda: self.img_list.delete(0, tk.END)).pack(fill=tk.X, pady=2)

        # 文件列表
        file_frame = ttk.LabelFrame(tab, text="文件列表(任意类型)", padding=4)
        file_frame.grid(row=1, column=1, sticky="nsew", padx=4, pady=4)
        self.file_list = tk.Listbox(file_frame, width=36, height=8, selectmode=tk.EXTENDED)
        self.file_list.pack(side=tk.LEFT, fill=tk.BOTH)
        file_btns = ttk.Frame(file_frame)
        file_btns.pack(side=tk.RIGHT, fill=tk.Y, padx=4)
        ttk.Button(file_btns, text="添加文件…", command=self.add_files).pack(fill=tk.X, pady=2)
        ttk.Button(file_btns, text="移除选中", command=lambda: self.remove_selected(self.file_list)).pack(fill=tk.X, pady=2)
        ttk.Button(file_btns, text="清空", command=lambda: self.file_list.delete(0, tk.END)).pack(fill=tk.X, pady=2)

        # 配对模式
        ttk.Label(tab, text="配对模式:").grid(row=2, column=0, sticky="w", **pad)
        self.pair_mode_var = tk.StringVar(value=PAIR_MODES[0])
        self.pair_combo = ttk.Combobox(tab, textvariable=self.pair_mode_var,
                                       values=PAIR_MODES, state="readonly", width=34)
        self.pair_combo.grid(row=2, column=1, sticky="w", **pad)
        ttk.Label(
            tab, text="同名配对:图片与文件主名相同(如 01.jpg + 01.md);"
                      "顺序配对:按添加顺序一一对应;全组合:每张图片配每个文件。",
            foreground="#888888", wraplength=560, justify=tk.LEFT,
        ).grid(row=3, column=0, columnspan=2, sticky="w", **pad)

        self.batch_info_var = tk.StringVar(value="(未选择)")
        ttk.Label(tab, textvariable=self.batch_info_var, foreground="#2a6df4").grid(
            row=4, column=0, columnspan=2, sticky="w", **pad)
        self._update_batch_info()

        self.img_list.bind("<<ListboxSelect>>", lambda _e: self._update_batch_info())
        self.file_list.bind("<<ListboxSelect>>", lambda _e: self._update_batch_info())

    def _update_batch_info(self):
        imgs = list(self.img_list.get(0, tk.END))
        files = list(self.file_list.get(0, tk.END))
        pairs, _ = build_pairs(imgs, files, self.pair_modes_index())
        self.batch_info_var.set(f"当前:{len(imgs)} 张图片 × {len(files)} 个文件 → 预计生成 {len(pairs)} 个产物")

    def pair_modes_index(self):
        try:
            return PAIR_MODES.index(self.pair_mode_var.get())
        except ValueError:
            return 0

    # ---------------- 公共控件 ----------------
    def toggle_quality(self):
        if self.compress_var.get():
            self.quality_scale.state(["!disabled"])
        else:
            self.quality_scale.state(["disabled"])

    def pick_outdir(self):
        d = filedialog.askdirectory(title="选择输出目录", initialdir=self.outdir_var.get())
        if d:
            self.outdir_var.set(d)

    def remove_selected(self, listbox):
        for idx in sorted(listbox.curselection(), reverse=True):
            listbox.delete(idx)
        self._update_batch_info()

    def add_images(self):
        paths = filedialog.askopenfilenames(
            title="选择图片(可多选)",
            filetypes=[("图片文件", "*.jpg *.jpeg *.png"), ("所有文件", "*.*")],
        )
        for p in paths:
            self.img_list.insert(tk.END, p)
        self._update_batch_info()

    def add_files(self):
        paths = filedialog.askopenfilenames(
            title="选择要嵌入的文件(可多选)",
            filetypes=[("所有文件", "*.*")],
        )
        for p in paths:
            self.file_list.insert(tk.END, p)
        self._update_batch_info()

    # ---------------- 单个合成 ----------------
    def pick_jpg(self):
        path = filedialog.askopenfilename(
            title="选择图片(JPG 或 PNG)",
            filetypes=[("图片文件", "*.jpg *.jpeg *.png"), ("所有文件", "*.*")],
        )
        if path:
            self.jpg_var.set(path)
            self.show_preview(path)

    def pick_file(self):
        path = filedialog.askopenfilename(
            title="选择要嵌入的文件(任意类型)",
            filetypes=[("所有文件", "*.*")],
        )
        if path:
            self.file_var.set(path)

    def on_file_changed(self, *args):
        path = self.file_var.get().strip()
        if path and os.path.isfile(path):
            kind, ext = detect_file_kind(path)
            size = os.path.getsize(path) / 1024
            rename_ext = ext.lstrip(".") if ext else "(无扩展名)"
            self.file_info_var.set(
                f"内嵌文件:{os.path.basename(path)} | 类型:{'文本' if kind == 'text' else '二进制'} | "
                f"{size:,.0f} KB | 改名后用 .{rename_ext} 打开"
            )
            base = os.path.splitext(os.path.basename(path))[0]
            if base and (not self.name_var.get() or self.name_var.get().endswith("_combined")):
                self.name_var.set(base + "_combined")
        else:
            self.file_info_var.set("(未选择文件)")

    def show_preview(self, path):
        if not HAS_PIL:
            self.preview.config(text=f"(已选择:{os.path.basename(path)})")
            return
        try:
            img = Image.open(path)
            img.thumbnail((340, 190))
            self._photo = ImageTk.PhotoImage(img)
            self.preview.config(image=self._photo, text="", width=340, height=190)
        except Exception:
            self.preview.config(image="", text="(无法预览该图片)", width=44, height=100)

    # ---------------- 合成入口(按当前选项卡) ----------------
    def do_combine(self):
        if self.nb.index(self.nb.select()) == 0:
            self.do_single()
        else:
            self.do_batch()

    def do_single(self):
        jpg_path = self.jpg_var.get().strip()
        file_path = self.file_var.get().strip()
        name = self.name_var.get().strip()
        outdir = self.outdir_var.get().strip() or OUTPUT_DIR

        if not jpg_path or not os.path.isfile(jpg_path):
            messagebox.showerror("错误", "请先选择有效的图片文件(JPG/PNG)。")
            return
        if not file_path or not os.path.isfile(file_path):
            messagebox.showerror("错误", "请先选择要嵌入的文件。")
            return
        if not name:
            messagebox.showerror("错误", "请填写输出文件名。")
            return

        if not name.lower().endswith(".jpg"):
            name += ".jpg"
        output_path = os.path.join(outdir, name)

        if os.path.exists(output_path):
            if not messagebox.askyesno("确认覆盖", f"文件已存在:\n{output_path}\n\n是否覆盖?"):
                return

        try:
            img_bytes, total_bytes, orig_name, kind, fmt, src_size = combine(
                jpg_path, file_path, output_path,
                compress=self.compress_var.get(), quality=self.quality_var.get())
        except ValueError as e:
            messagebox.showerror("合成失败", str(e))
            return
        except Exception as e:
            messagebox.showerror("合成失败", f"发生错误:\n{e}")
            return

        if not verify_image(output_path):
            messagebox.showerror("验证失败", "合成文件无法作为图片打开,请检查源图片。")
            return

        rename_ext = os.path.splitext(orig_name)[1] or ".txt"
        lines = [
            "合成成功!\n",
            f"内嵌文件:{orig_name}",
            f"文件类型:{'文本' if kind == 'text' else '二进制'}",
            f"改名提示:把后缀改成【{rename_ext}】即可使用内嵌内容",
            f"源图片格式:{fmt}",
            f"源图片大小:{src_size / 1024:,.0f} KB",
            f"输出文件大小:{total_bytes / 1024:,.1f} KB",
        ]
        if self.compress_var.get() and src_size > 0:
            saved = max(0, 1 - total_bytes / src_size)
            lines.append(f"体积压缩:节省约 {saved * 100:.0f}%")
        lines.append("")
        lines.append(f"· 保存位置:{output_path}")

        messagebox.showinfo("完成", "\n".join(lines))
        self.status_var.set(f"已生成:{os.path.basename(output_path)}")

    def do_batch(self):
        images = list(self.img_list.get(0, tk.END))
        files = list(self.file_list.get(0, tk.END))
        outdir = self.outdir_var.get().strip() or OUTPUT_DIR
        mode_idx = self.pair_modes_index()

        pairs, notes = build_pairs(images, files, mode_idx)
        if not pairs:
            messagebox.showerror("错误", "\n".join(notes) or "请先添加图片与文件。")
            return

        if notes:
            preview = "\n".join(notes[:8]) + ("\n…" if len(notes) > 8 else "")
            if not messagebox.askyesno("配对提示", f"{preview}\n\n预计生成 {len(pairs)} 个产物,是否继续?"):
                return

        os.makedirs(outdir, exist_ok=True)
        compress = self.compress_var.get()
        quality = self.quality_var.get()

        def progress(done, total, desc):
            self.status_var.set(f"批量合成中 {done}/{total}:{desc}")
            self.root.update_idletasks()

        results, failures = combine_batch(
            pairs, outdir, compress, quality,
            cartesian=(mode_idx == 4), on_progress=progress)

        # 汇总
        lines = [f"批量合成完成:成功 {len(results)} 个,失败 {len(failures)} 个。\n"]
        for out, orig, kind in results[:15]:
            lines.append(f"· {os.path.basename(out)}  ←  {orig}({'文本' if kind == 'text' else '二进制'})")
        if len(results) > 15:
            lines.append(f"… 其余 {len(results) - 15} 个略")
        if failures:
            lines.append("\n失败明细:")
            for img, f, err in failures[:10]:
                lines.append(f"· {os.path.basename(img)} + {os.path.basename(f)}:{err}")
        lines.append(f"\n保存目录:{outdir}")
        messagebox.showinfo("批量完成", "\n".join(lines))
        self.status_var.set(f"批量完成:成功 {len(results)},失败 {len(failures)}")
        self._update_batch_info()

    # ---------------- 解包 ----------------
    def do_extract(self):
        path = filedialog.askopenfilename(
            title="选择要解包的合成文件(.jpg)",
            filetypes=[("合成文件", "*.jpg *.jpeg"), ("所有文件", "*.*")],
        )
        if not path:
            return
        try:
            result = extract_file(path)
        except Exception as e:
            messagebox.showerror("提取失败", f"发生错误:\n{e}")
            return
        if result is None:
            messagebox.showerror("提取失败", "该文件中未发现内嵌内容,可能不是本工具合成的文件。")
            return
        name, content = result
        outdir = self.outdir_var.get().strip() or OUTPUT_DIR
        out_path = unique_path(os.path.join(outdir, name))
        with open(out_path, "wb") as f:
            f.write(content)
        messagebox.showinfo("提取成功", f"已还原:{out_path}\n({len(content):,} 字节)")
        self.status_var.set(f"已提取:{name}")


def main():
    root = tk.Tk()
    try:
        root.tk.call("tk", "scaling", 1.25)
    except Exception:
        pass
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
