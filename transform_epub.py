import os
import re
import asyncio

from ebooklib import epub
from bs4 import BeautifulSoup
from edge_tts import Communicate
from tqdm.asyncio import tqdm_asyncio

# ======== 配置区域 ========
VOICE = "zh-CN-XiaoxiaoNeural"
RATE = "+0%"
VOLUME = "+0%"

OUTPUT_DIR = "mp3"              # 输出目录（按你现在的目录名来）
MAX_CONCURRENCY = 10            # 并发数：一次最多转换 N 章
MAX_CHUNK_LEN = 30000           # 每次 TTS 文本最大长度（避免过长）

MIN_CHAPTER_NUM = 0 # 1847          # 只从第 1847 章往后生成
# =========================


def sanitize_filename(name: str) -> str:
    """去掉文件名里的非法字符，控制长度"""
    name = re.sub(r"[\\/:*?\"<>|]", "_", name)
    name = re.sub(r"\s+", "_", name).strip("_")
    if not name:
        name = "chapter"
    return name[:80]


def extract_chapters(book):
    """
    按阅读顺序提取章节：[(title, text), ...]
    兼容新版 ebooklib（EpubHtml.media_type）
    """
    chapters = []

    spine = book.spine  # 决定章节顺序

    for order, comp in enumerate(spine, start=1):
        # spine 里的元素可能是：
        # 1. ('chap1',) 这样的 id 元组
        # 2. 直接是 EpubHtml 对象
        if isinstance(comp, tuple):
            item_ref = comp[0]
        else:
            item_ref = comp

        if isinstance(item_ref, epub.EpubHtml):
            item = item_ref
        else:
            item = book.get_item_with_id(item_ref)

        if item is None:
            continue

        # 只处理 HTML 文档
        if getattr(item, "media_type", "") != "application/xhtml+xml":
            continue

        # 解析正文
        soup = BeautifulSoup(item.get_body_content(), "html.parser")
        text = soup.get_text(separator="\n", strip=True)
        if not text.strip():
            continue

        # 找标题：优先 h1/h2/h3
        title_tag = soup.find(["h1", "h2", "h3"])
        if title_tag and title_tag.get_text(strip=True):
            title = title_tag.get_text(strip=True)
        else:
            title = f"Chapter_{order}"

        chapters.append((title, text))

    return chapters


def split_text(text, max_len=3000):
    """把长文本按行切块，保证每块长度 <= max_len"""
    chunks = []
    current = ""

    for line in text.splitlines():
        if len(current) + len(line) + 1 > max_len:
            chunks.append(current)
            current = line + "\n"
        else:
            current += line + "\n"

    if current.strip():
        chunks.append(current)
    return chunks


async def save_chapter_as_mp3(title: str, text: str, index: int, semaphore: asyncio.Semaphore):
    """并发安全：限制同时执行的合成任务数量"""
    async with semaphore:
        safe_title = sanitize_filename(title)
        filename = f"{index:02d}_{safe_title}.mp3"
        os.makedirs(OUTPUT_DIR, exist_ok=True)
        filepath = os.path.join(OUTPUT_DIR, filename)

        text_chunks = split_text(text, MAX_CHUNK_LEN)
        full_text = "\n".join(text_chunks)

        communicate = Communicate(full_text, VOICE, rate=RATE, volume=VOLUME)
        await communicate.save(filepath)


async def epub_to_mp3_chapters(epub_path: str):
    book = epub.read_epub(epub_path)
    chapters = extract_chapters(book)
    n = len(chapters)

    if n == 0:
        print("EPUB 中没有可读章节")
        return

    print(f"解析到 {n} 个章节，开始并行转换...\n")

    semaphore = asyncio.Semaphore(MAX_CONCURRENCY)
    tasks = []

    for idx, (title, text) in enumerate(chapters, start=1):
        # ---- 从标题中解析“第xxxx章”的章节号 ----
        # 匹配形式：第1847章、第 1847 章 等
        m = re.search(r"第\s*(\d+)\s*章", title)
        if m:
            chap_no = int(m.group(1))
        else:
            # 解析不到就用顺序号兜底
            chap_no = idx

        # ---- 只处理第 MIN_CHAPTER_NUM 章及之后 ----
        if chap_no < MIN_CHAPTER_NUM:
            # 之前的章节全部跳过
            # print(f"跳过 {title}（章节号 {chap_no}）")
            continue

        # ---- 先检查文件是否已经存在且非空，避免重复请求 API ----
        safe_title = sanitize_filename(title)
        filename = f"{idx:02d}_{safe_title}.mp3"
        os.makedirs(OUTPUT_DIR, exist_ok=True)
        filepath = os.path.join(OUTPUT_DIR, filename)

        if os.path.exists(filepath) and os.path.getsize(filepath) > 0:
            # 已经有转换成功的音频就直接跳过
            print(f"已存在非空文件，跳过：{filename}")
            continue

        print(f"将生成：{title} -> {filename}")
        tasks.append(asyncio.create_task(save_chapter_as_mp3(title, text, idx, semaphore)))

    if not tasks:
        print("没有需要转换的章节（可能都在 1847 章之前，或已有非空 mp3）。")
        return

    # 使用 tqdm 显示异步任务进度
    for f in tqdm_asyncio.as_completed(tasks, total=len(tasks), desc="转换中"):
        await f

    print("\n全部目标章节转换完成！输出目录：", OUTPUT_DIR)


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 2:
        print("用法: python epub_to_mp3_chapters.py book.epub")
        sys.exit(1)

    epub_file = sys.argv[1]
    asyncio.run(epub_to_mp3_chapters(epub_file))
