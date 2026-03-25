from __future__ import annotations

import io
import re
import tempfile
import wave
from collections import Counter
from pathlib import Path
from typing import Any

_SYMBOLIC_EXTENSIONS = {"mid", "midi", "musicxml", "mxl", "xml", "abc"}

_POPULAR_PROGRESSIONS: list[dict[str, Any]] = [
    {
        "name": "万能流行四和弦",
        "style": "pop",
        "mood": "uplifting",
        "section": "chorus",
        "progression": ["C", "G", "Am", "F"],
        "roman_numerals": ["I", "V", "vi", "IV"],
        "tempo_range": "88-116 BPM",
        "feel": "明亮、朗朗上口",
        "description": "最常见的华语流行副歌模板，适合主旋律大开口与 Hook 重复。",
        "arrangement_tip": "主歌可减配钢琴+Pad，副歌再补鼓组与和声堆叠。",
    },
    {
        "name": "抒情慢歌经典走向",
        "style": "ballad",
        "mood": "emotional",
        "section": "verse",
        "progression": ["Am", "F", "C", "G"],
        "roman_numerals": ["vi", "IV", "I", "V"],
        "tempo_range": "68-90 BPM",
        "feel": "叙事、柔和",
        "description": "适合都市抒情和情绪堆积，主歌更容易承载长线条旋律。",
        "arrangement_tip": "建议加入钢琴分解和弦、弦乐长音和少量环境氛围。",
    },
    {
        "name": "City Pop 夜色循环",
        "style": "citypop",
        "mood": "groovy",
        "section": "verse",
        "progression": ["Fmaj7", "Em7", "Dm7", "G7"],
        "roman_numerals": ["IVmaj7", "iii7", "ii7", "V7"],
        "tempo_range": "92-108 BPM",
        "feel": "都市、松弛、复古",
        "description": "适合复古都市感主歌，和声色彩丰富，利于贝斯线条发挥。",
        "arrangement_tip": "电钢、切分贝斯、轻 Funk 吉他和小军鼓边击会比较出效果。",
    },
    {
        "name": "R&B 柔和挂留",
        "style": "rnb",
        "mood": "sensual",
        "section": "chorus",
        "progression": ["Dm9", "G13", "Cmaj9", "Am9"],
        "roman_numerals": ["ii9", "V13", "Imaj9", "vi9"],
        "tempo_range": "72-96 BPM",
        "feel": "丝滑、律动",
        "description": "适合现代 R&B 与 Soul 风格，副歌可做大量延音与假声。",
        "arrangement_tip": "鼓组多用后拍和 ghost note，和弦音色建议 Rhodes 或软合成器。",
    },
    {
        "name": "民谣叙事骨架",
        "style": "folk",
        "mood": "warm",
        "section": "verse",
        "progression": ["G", "D", "Em", "C"],
        "roman_numerals": ["I", "V", "vi", "IV"],
        "tempo_range": "76-102 BPM",
        "feel": "温暖、口语化",
        "description": "适合木吉他弹唱，旋律空间较大，易于承载故事线歌词。",
        "arrangement_tip": "可从单吉他开始，逐渐加入口琴、轻打击和合声。",
    },
    {
        "name": "摇滚推进",
        "style": "rock",
        "mood": "driving",
        "section": "chorus",
        "progression": ["Em", "C", "G", "D"],
        "roman_numerals": ["vi", "IV", "I", "V"],
        "tempo_range": "112-140 BPM",
        "feel": "推进、外放",
        "description": "适合情绪宣泄型副歌，吉他失真与鼓的推进感很强。",
        "arrangement_tip": "副歌建议双轨吉他铺满中频，Bass 跟根音加八度冲击。",
    },
    {
        "name": "K-Pop 预副歌上升",
        "style": "kpop",
        "mood": "lift",
        "section": "prechorus",
        "progression": ["Bm", "D", "A", "E"],
        "roman_numerals": ["ii", "IV", "I", "V"],
        "tempo_range": "96-124 BPM",
        "feel": "蓄力、上扬",
        "description": "适合预副歌制造升空感，为 Drop 或副歌做能量过渡。",
        "arrangement_tip": "从空鼓和 Pad 开始，逐步加 riser、鼓 fill 和八度堆叠。",
    },
    {
        "name": "EDM 主副歌框架",
        "style": "edm",
        "mood": "anthemic",
        "section": "drop",
        "progression": ["F", "Am", "C", "G"],
        "roman_numerals": ["IV", "vi", "I", "V"],
        "tempo_range": "120-128 BPM",
        "feel": "大开大合、广场感",
        "description": "适合 Drop 或电子流行副歌，和弦变化直接，便于做合成器旋律。",
        "arrangement_tip": "Drop 段建议用 supersaw 和 sidechain，主歌留更多空间给人声。",
    },
    {
        "name": "Trap 氛围循环",
        "style": "trap",
        "mood": "dark",
        "section": "loop",
        "progression": ["Fm", "Db", "Ab", "Eb"],
        "roman_numerals": ["i", "VI", "III", "VII"],
        "tempo_range": "130-150 BPM（Half-time 65-75）",
        "feel": "冷感、悬浮",
        "description": "适合说唱/氛围 Trap，Loop 感强，适合旋律重复与节奏变化。",
        "arrangement_tip": "808 先定根音，和声尽量少但音色要厚，帽子做细密变化。",
    },
    {
        "name": "国风抒情流行",
        "style": "oriental-pop",
        "mood": "nostalgic",
        "section": "verse",
        "progression": ["Dm", "Bb", "F", "C"],
        "roman_numerals": ["vi", "IV", "I", "V"],
        "tempo_range": "74-98 BPM",
        "feel": "古典、留白",
        "description": "适合国风流行和叙事抒情，容易兼容五声音阶旋律。",
        "arrangement_tip": "加入古筝/箫点缀时，主旋律尽量保持简洁，避免编配过满。",
    },
]


def is_supported_symbolic_file(filename: str) -> bool:
    ext = Path(filename or "").suffix.lower().lstrip(".")
    return ext in _SYMBOLIC_EXTENSIONS


def _load_music21():
    try:
        from music21 import chord, converter, instrument, interval, key, meter, note, pitch, roman, tempo, stream
    except ImportError as exc:
        raise ImportError("符号音乐分析需要安装 music21：pip install music21") from exc
    return {
        "chord": chord,
        "converter": converter,
        "instrument": instrument,
        "interval": interval,
        "key": key,
        "meter": meter,
        "note": note,
        "pitch": pitch,
        "roman": roman,
        "tempo": tempo,
        "stream": stream,
    }


def _parse_score_bytes(filename: str, data: bytes):
    ext = Path(filename or "").suffix or ".mid"
    music21 = _load_music21()
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=ext) as temp_file:
            temp_file.write(data)
            temp_path = Path(temp_file.name)
        return music21["converter"].parse(str(temp_path))
    except Exception as exc:
        raise ValueError(f"无法解析该符号音乐文件：{exc}") from exc
    finally:
        if temp_path is not None and temp_path.exists():
            try:
                temp_path.unlink()
            except Exception:
                pass


def _format_pitch(value: int) -> str:
    music21 = _load_music21()
    return music21["pitch"].Pitch(midi=int(value)).nameWithOctave


def _chord_label(chord_obj) -> str:
    root = chord_obj.root()
    if root is None:
        return chord_obj.commonName or "Unknown"
    root_name = root.name.replace("-", "b")
    quality = getattr(chord_obj, "quality", "") or ""
    suffix_map = {
        "major": "",
        "minor": "m",
        "diminished": "dim",
        "augmented": "aug",
        "dominant": "7",
        "major-seventh": "maj7",
        "minor-seventh": "m7",
        "half-diminished": "m7b5",
    }
    suffix = suffix_map.get(quality, quality)
    return f"{root_name}{suffix}".strip()


def analyze_symbolic_demo(filename: str, data: bytes) -> dict[str, Any]:
    if not is_supported_symbolic_file(filename):
        raise ValueError("仅支持 mid/midi/musicxml/mxl/xml/abc 等符号音乐格式。")

    m21 = _load_music21()
    score = _parse_score_bytes(filename, data)
    note_type = m21["note"].Note
    chord_type = m21["chord"].Chord
    interval_mod = m21["interval"]
    meter_type = m21["meter"].TimeSignature
    tempo_type = m21["tempo"].MetronomeMark
    instrument_type = m21["instrument"].Instrument
    roman_mod = m21["roman"]
    stream_measure = m21["stream"].Measure

    flat_notes = [item for item in score.recurse().notes if isinstance(item, note_type)]
    note_count = len(flat_notes)
    measure_count = len(list(score.recurse().getElementsByClass(stream_measure))) or None

    detected_key = None
    try:
        detected_key = score.analyze("key")
    except Exception:
        detected_key = None

    time_signature = None
    for sig in score.recurse().getElementsByClass(meter_type):
        time_signature = sig.ratioString
        if time_signature:
            break

    tempo_bpm = None
    for item in score.recurse().getElementsByClass(tempo_type):
        if item.number:
            tempo_bpm = float(item.number)
            break

    pitch_range = None
    top_pitches: list[str] = []
    if flat_notes:
        midi_values = [n.pitch.midi for n in flat_notes if n.pitch is not None]
        if midi_values:
            pitch_range = f"{_format_pitch(min(midi_values))} - {_format_pitch(max(midi_values))}"
        pitch_counter = Counter(n.pitch.nameWithOctave for n in flat_notes if n.pitch is not None)
        top_pitches = [name for name, _ in pitch_counter.most_common(8)]

    top_intervals: list[str] = []
    if len(flat_notes) >= 2:
        interval_counter: Counter[str] = Counter()
        for previous, current in zip(flat_notes, flat_notes[1:]):
            try:
                label = interval_mod.Interval(previous, current).simpleName
            except Exception:
                continue
            interval_counter[label] += 1
        top_intervals = [name for name, _ in interval_counter.most_common(6)]

    chordified = score.chordify()
    chord_counter: Counter[str] = Counter()
    roman_counter: Counter[str] = Counter()
    progression_sequence: list[str] = []
    roman_sequence: list[str] = []
    last_label = ""
    for item in chordified.recurse().notes:
        if not isinstance(item, chord_type):
            continue
        label = _chord_label(item)
        chord_counter[label] += 1
        if label != last_label:
            progression_sequence.append(label)
            last_label = label
        if detected_key is not None:
            try:
                rn = roman_mod.romanNumeralFromChord(item, detected_key).figure
            except Exception:
                rn = None
            if rn:
                roman_counter[rn] += 1
                if not roman_sequence or roman_sequence[-1] != rn:
                    roman_sequence.append(rn)

    primary_chords = [name for name, _ in chord_counter.most_common(8)]
    primary_romans = [name for name, _ in roman_counter.most_common(8)] or roman_sequence[:8]

    instrument_names = []
    for item in score.recurse().getElementsByClass(instrument_type):
        name = (item.partName or item.instrumentName or item.bestName() or "").strip()
        if name and name not in instrument_names:
            instrument_names.append(name)

    total_quarter_length = float(score.highestTime or 0)
    format_name = Path(filename).suffix.lower().lstrip(".") or "unknown"
    key_name = detected_key.tonic.name.replace("-", "b") if detected_key is not None else None
    mode = detected_key.mode if detected_key is not None else None
    full_key = f"{key_name} {mode}" if key_name and mode else None

    lines = ["## Demo 分析概览"]
    lines.append(f"- 文件格式：{format_name}")
    if full_key:
        lines.append(f"- 调性：{full_key}")
    if time_signature:
        lines.append(f"- 拍号：{time_signature}")
    if tempo_bpm is not None:
        lines.append(f"- 速度：约 {round(tempo_bpm, 1)} BPM")
    if measure_count is not None:
        lines.append(f"- 小节数：{measure_count}")
    lines.append(f"- 音符数：{note_count}")
    if pitch_range:
        lines.append(f"- 音域：{pitch_range}")
    lines.append(f"- 总时值（四分音符单位）：{round(total_quarter_length, 2)}")
    if instrument_names:
        lines.append(f"- 乐器线索：{', '.join(instrument_names[:6])}")

    if top_pitches:
        lines.append("")
        lines.append("## 高频音高")
        for item in top_pitches[:6]:
            lines.append(f"- {item}")

    if primary_chords:
        lines.append("")
        lines.append("## 主要和弦")
        for item in primary_chords[:6]:
            lines.append(f"- {item}")

    if primary_romans:
        lines.append("")
        lines.append("## Roman Numeral 走向")
        lines.append("- " + " - ".join(primary_romans[:6]))
    elif progression_sequence:
        lines.append("")
        lines.append("## 和弦走向切片")
        lines.append("- " + " - ".join(progression_sequence[:8]))

    if top_intervals:
        lines.append("")
        lines.append("## 常见旋律音程")
        for item in top_intervals[:6]:
            lines.append(f"- {item}")

    lines.append("")
    lines.append("## 作曲建议")
    if primary_chords:
        lines.append(f"- 可围绕 {', '.join(primary_chords[:4])} 继续发展副歌或桥段。")
    if top_intervals:
        lines.append(f"- 旋律目前常见音程为 {', '.join(top_intervals[:3])}，可用作动机重复与变奏依据。")
    if time_signature and tempo_bpm is not None:
        lines.append(f"- 在 {time_signature} / {round(tempo_bpm)} BPM 框架下，可尝试对比更密集的鼓点或更稀疏的切分。")
    if not primary_chords and not top_intervals:
        lines.append("- 当前 demo 可解析信息有限，建议补充更完整的 MIDI / MusicXML 段落。")

    return {
        "filename": filename,
        "format": format_name,
        "key_signature": full_key,
        "mode": mode,
        "time_signature": time_signature,
        "tempo_bpm": tempo_bpm,
        "measure_count": measure_count,
        "note_count": note_count,
        "pitch_range": pitch_range,
        "top_pitches": top_pitches,
        "top_intervals": top_intervals,
        "primary_chords": primary_chords,
        "roman_numerals": primary_romans,
        "instruments": instrument_names,
        "analysis_markdown": "\n".join(lines),
    }


def extract_symbolic_music_text(filename: str, data: bytes) -> str:
    analysis = analyze_symbolic_demo(filename, data)
    return analysis["analysis_markdown"]


def get_popular_progressions(
    *,
    style: str | None = None,
    mood: str | None = None,
    section: str | None = None,
    limit: int = 10,
) -> list[dict[str, Any]]:
    rows = list(_POPULAR_PROGRESSIONS)
    if style:
        style_lc = style.strip().lower()
        rows = [item for item in rows if item["style"].lower() == style_lc]
    if mood:
        mood_lc = mood.strip().lower()
        rows = [item for item in rows if mood_lc in item["mood"].lower()]
    if section:
        section_lc = section.strip().lower()
        rows = [item for item in rows if item["section"].lower() == section_lc]
    return rows[: max(1, min(limit, 20))]


def _parse_tempo_range(raw: str | None) -> tuple[int, int] | None:
    if not raw:
        return None
    numbers: list[int] = []
    current = ""
    for char in raw:
        if char.isdigit():
            current += char
        elif current:
            numbers.append(int(current))
            current = ""
    if current:
        numbers.append(int(current))
    if len(numbers) >= 2:
        return numbers[0], numbers[1]
    if len(numbers) == 1:
        return numbers[0], numbers[0]
    return None


def suggest_progressions_from_analysis(
    analysis: dict[str, Any],
    *,
    limit: int = 3,
) -> list[dict[str, Any]]:
    note_mode = (analysis.get("mode") or "").lower()
    tempo_bpm = analysis.get("tempo_bpm")
    primary_chords = {item.upper() for item in analysis.get("primary_chords") or []}

    major_moods = {"uplifting", "warm", "lift", "anthemic", "groovy"}
    minor_moods = {"emotional", "sensual", "dark", "nostalgic"}

    scored: list[tuple[int, dict[str, Any]]] = []
    for item in _POPULAR_PROGRESSIONS:
        score = 0
        mood = item["mood"].lower()
        tempo_range = _parse_tempo_range(item.get("tempo_range"))
        progression_chords = {chord.upper() for chord in item.get("progression", [])}

        overlap_count = len(primary_chords & progression_chords)
        score += overlap_count * 4

        if note_mode == "major" and mood in major_moods:
            score += 3
        if note_mode == "minor" and mood in minor_moods:
            score += 3

        if isinstance(tempo_bpm, (int, float)) and tempo_range:
            lower, upper = tempo_range
            if lower <= tempo_bpm <= upper:
                score += 3
            else:
                distance = min(abs(tempo_bpm - lower), abs(tempo_bpm - upper))
                if distance <= 8:
                    score += 1

        if analysis.get("time_signature") == "4/4":
            score += 1

        scored.append((score, item))

    scored.sort(key=lambda item: item[0], reverse=True)
    return [item for _, item in scored[: max(1, min(limit, 8))]]


def build_progressions_markdown(
    *,
    style: str | None = None,
    mood: str | None = None,
    section: str | None = None,
    limit: int = 10,
) -> str:
    rows = get_popular_progressions(style=style, mood=mood, section=section, limit=limit)
    if not rows:
        return "## 热门和弦模板\n当前筛选条件下没有匹配结果。"

    lines = ["## 热门和弦模板"]
    for item in rows:
        lines.append(f"### {item['name']}")
        lines.append(f"- 风格：{item['style']}")
        lines.append(f"- 情绪：{item['mood']}")
        lines.append(f"- 段落：{item['section']}")
        lines.append(f"- 和弦：{' - '.join(item['progression'])}")
        lines.append(f"- Roman Numeral：{' - '.join(item['roman_numerals'])}")
        if item.get('tempo_range'):
            lines.append(f"- 速度建议：{item['tempo_range']}")
        if item.get('feel'):
            lines.append(f"- 听感：{item['feel']}")
        lines.append(f"- 说明：{item['description']}")
        if item.get('arrangement_tip'):
            lines.append(f"- 编曲提示：{item['arrangement_tip']}")
        lines.append("")
    return "\n".join(lines).strip()


_COMPOSITION_KEYWORDS = {
    "作曲", "编曲", "和弦", "和声", "进行", "副歌", "主歌", "桥段", "prechorus", "chorus",
    "bass", "贝斯", "鼓型", "鼓组", "drop", "hook", "旋律动机", "配器", "arrangement",
}

_LYRIC_KEYWORDS = {
    "作词", "歌词", "写词", "填词", "押韵", "韵脚", "hook词", "副歌词", "主歌词",
    "歌词改写", "歌词续写", "歌词风格", "文案歌词", "中文词", "英文词",
}

_STYLE_KEYWORDS = {
    "pop": ["pop", "流行", "华语流行", "流行乐"],
    "ballad": ["ballad", "抒情", "慢歌", "情歌"],
    "citypop": ["city pop", "citypop", "都市复古"],
    "rnb": ["r&b", "rnb", "rb", "灵魂乐"],
    "folk": ["folk", "民谣", "弹唱"],
    "rock": ["rock", "摇滚"],
    "kpop": ["k-pop", "kpop", "韩流", "韩式流行"],
    "edm": ["edm", "电子", "电音"],
    "trap": ["trap", "陷阱", "说唱"],
    "oriental-pop": ["国风", "中国风", "古风"],
}

_MOOD_KEYWORDS = {
    "uplifting": ["明亮", "积极", "热血", "向上"],
    "emotional": ["伤感", "抒情", "情绪", "催泪"],
    "groovy": ["律动", "摇摆", "松弛"],
    "sensual": ["丝滑", "性感", "暧昧"],
    "warm": ["温暖", "治愈", "舒服"],
    "driving": ["推进", "冲", "爆发"],
    "lift": ["上扬", "升空", "蓄力"],
    "anthemic": ["史诗", "大开大合", "广场感"],
    "dark": ["暗黑", "阴郁", "冷感"],
    "nostalgic": ["怀旧", "复古", "古典"],
}

_SECTION_KEYWORDS = {
    "verse": ["主歌", "verse"],
    "prechorus": ["预副歌", "pre-chorus", "prechorus"],
    "chorus": ["副歌", "chorus"],
    "bridge": ["桥段", "bridge"],
    "drop": ["drop", "高潮"],
    "loop": ["loop", "循环"],
}

_CHORD_TOKEN_PATTERN = re.compile(
    r"(?<![A-Za-z0-9#b])"
    r"([A-Ga-g](?:#|b)?(?:maj7|maj9|maj|min|m|dim|aug|sus2|sus4|add9|7|9|11|13)?(?:/[A-Ga-g](?:#|b)?)?)"
    r"(?![A-Za-z0-9])"
)


def _normalize_chord_token(token: str) -> str:
    raw = (token or "").strip()
    if not raw:
        return ""

    if "/" in raw:
        head, bass = raw.split("/", 1)
    else:
        head, bass = raw, ""

    if not head:
        return ""

    root = head[0].upper()
    index = 1
    if len(head) > 1 and head[1] in {"#", "b"}:
        root += head[1]
        index = 2

    quality = head[index:]
    normalized_quality = quality.lower()
    normalized_quality = normalized_quality.replace("major", "maj")
    normalized_quality = normalized_quality.replace("minor", "m")
    normalized_quality = normalized_quality.replace("min", "m")

    normalized = f"{root}{normalized_quality}"
    bass = bass.strip()
    if bass:
        bass_root = bass[0].upper()
        if len(bass) > 1 and bass[1] in {"#", "b"}:
            bass_root += bass[1]
        normalized = f"{normalized}/{bass_root}"
    return normalized


def _extract_user_progression(question: str) -> list[str]:
    text = question or ""
    if not text.strip():
        return []

    matches = list(_CHORD_TOKEN_PATTERN.finditer(text))
    if not matches:
        return []

    clusters: list[list[str]] = []
    current_cluster: list[str] = []
    previous_end = -1

    for matched in matches:
        token = _normalize_chord_token(matched.group(1))
        if not token:
            continue

        if not current_cluster:
            current_cluster = [token]
            previous_end = matched.end()
            continue

        between = text[previous_end:matched.start()]
        if re.fullmatch(r"[\s,，、/|\\\-~至到:：]*", between):
            current_cluster.append(token)
        else:
            if len(current_cluster) >= 3:
                clusters.append(current_cluster)
            current_cluster = [token]
        previous_end = matched.end()

    if len(current_cluster) >= 3:
        clusters.append(current_cluster)

    if not clusters:
        return []

    best_cluster = max(clusters, key=len)
    unique: list[str] = []
    for chord in best_cluster:
        if chord not in unique:
            unique.append(chord)
    return unique[:8]


def _decorate_chord(chord: str) -> str:
    lowered = chord.lower()
    if any(item in lowered for item in ["maj", "dim", "aug", "sus", "add", "7", "9", "11", "13"]):
        return chord
    if lowered.endswith("m"):
        return f"{chord}7"
    return f"{chord}add9"


def _bars_line(chords: list[str], *, bars: int) -> str:
    if not chords:
        return ""
    repeated = (chords * ((bars + len(chords) - 1) // len(chords)))[:bars]
    return " | ".join(repeated)


def _roman_in_c_major(chords: list[str]) -> list[str]:
    if not chords:
        return []

    degree_map = {
        ("C", "major"): "I",
        ("D", "minor"): "ii",
        ("E", "minor"): "iii",
        ("F", "major"): "IV",
        ("G", "major"): "V",
        ("A", "minor"): "vi",
        ("B", "diminished"): "vii°",
    }

    romans: list[str] = []
    for chord in chords:
        head = chord.split("/", 1)[0]
        root = head[0].upper()
        pos = 1
        if len(head) > 1 and head[1] in {"#", "b"}:
            root += head[1]
            pos = 2
        quality = head[pos:].lower()

        if quality.startswith("maj") or quality == "":
            quality_key = "major"
        elif quality.startswith("m") and not quality.startswith("maj"):
            quality_key = "minor"
        elif "dim" in quality:
            quality_key = "diminished"
        else:
            return []

        mapped = degree_map.get((root, quality_key))
        if not mapped:
            return []
        romans.append(mapped)
    return romans

_STYLE_ARRANGEMENT_GUIDE: dict[str, dict[str, str]] = {
    "pop": {
        "instruments": "主歌钢琴或分解和弦吉他铺底，副歌叠加 Pad、双层和声与主旋律反向 Counter。",
        "bass": "主歌以根音+五度稳住，副歌加八度跳进与经过音形成推动。",
        "drums": "主歌可半开节奏，副歌切回标准 4-on-the-floor 或强后拍军鼓强化 Hook。",
    },
    "ballad": {
        "instruments": "钢琴为主，弦乐长音铺情绪，副歌加入高频钢片或轻合成器点亮。",
        "bass": "多用长时值根音，句尾用 2-3 个经过音连接下句。",
        "drums": "以 brush 或轻鼓组为主，副歌开踩镲与军鼓尾音做情绪提升。",
    },
    "rnb": {
        "instruments": "Rhodes/EP + 柔和 Pad + 点状吉他，保留人声中频空间。",
        "bass": "围绕和弦三音与七音做滑音连接，避免全程只走根音。",
        "drums": "后拍略靠后，加入 ghost note 和细碎 hi-hat 滚奏增强律动。",
    },
    "edm": {
        "instruments": "主歌留白，预副歌逐步堆 riser，Drop 使用 supersaw 与主 lead 双层。",
        "bass": "Drop 用 sidechain 的长音根音，句尾可加 1/8 切分补冲击。",
        "drums": "主段四拍地鼓，预副歌加滚奏和填充，Drop 强化 clap/snare。",
    },
    "trap": {
        "instruments": "氛围 Pad + bell/pluck 小动机，避免编配过密。",
        "bass": "808 以根音为核心，适度滑音到下个和弦根音。",
        "drums": "半拍感鼓组，帽子以 1/16 为基底穿插三连音变化。",
    },
}


def is_composition_request(question: str) -> bool:
    lowered = (question or "").lower()
    if not lowered.strip():
        return False
    return any(keyword in lowered for keyword in _COMPOSITION_KEYWORDS)


def is_lyric_request(question: str) -> bool:
    lowered = (question or "").lower()
    if not lowered.strip():
        return False
    return any(keyword in lowered for keyword in _LYRIC_KEYWORDS)


def extract_composition_preferences(question: str) -> dict[str, Any]:
    lowered = (question or "").lower()
    style = None
    mood = None
    section = None

    for key, values in _STYLE_KEYWORDS.items():
        if any(item in lowered for item in values):
            style = key
            break

    for key, values in _MOOD_KEYWORDS.items():
        if any(item in lowered for item in values):
            mood = key
            break

    matched_sections: list[str] = []
    for key, values in _SECTION_KEYWORDS.items():
        if any(item in lowered for item in values):
            matched_sections.append(key)
    if len(matched_sections) == 1:
        section = matched_sections[0]

    limit = 3
    count_match = re.search(r"(\d+)\s*(?:个|组|套|条)?(?:和弦|方案|进[行行])", lowered)
    if count_match:
        try:
            parsed = int(count_match.group(1))
            limit = max(1, min(parsed, 6))
        except ValueError:
            limit = 3

    input_progression = _extract_user_progression(question)
    if input_progression:
        limit = max(limit, 1)

    return {
        "style": style,
        "mood": mood,
        "section": section,
        "limit": limit,
        "input_progression": input_progression,
    }


def extract_demo_signals_from_text(text: str) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "key_signature": None,
        "mode": None,
        "time_signature": None,
        "tempo_bpm": None,
        "primary_chords": [],
        "top_intervals": [],
    }
    if not text:
        return payload

    key_match = re.search(r"调性[:：]\s*([^\n]+)", text)
    if key_match:
        payload["key_signature"] = key_match.group(1).strip()
        lowered_key = payload["key_signature"].lower()
        if "major" in lowered_key or "大调" in lowered_key:
            payload["mode"] = "major"
        elif "minor" in lowered_key or "小调" in lowered_key:
            payload["mode"] = "minor"

    meter_match = re.search(r"拍号[:：]\s*([^\n]+)", text)
    if meter_match:
        payload["time_signature"] = meter_match.group(1).strip()

    tempo_match = re.search(r"(?:速度[:：]\s*约?\s*)?(\d+(?:\.\d+)?)\s*BPM", text, flags=re.IGNORECASE)
    if tempo_match:
        try:
            payload["tempo_bpm"] = float(tempo_match.group(1))
        except ValueError:
            payload["tempo_bpm"] = None

    chord_block_match = re.search(r"##\s*主要和弦\s*\n([\s\S]*?)(?:\n##|$)", text)
    if chord_block_match:
        chords = re.findall(r"-\s*([^\n]+)", chord_block_match.group(1))
        payload["primary_chords"] = [item.strip() for item in chords if item.strip()][:8]

    interval_block_match = re.search(r"##\s*常见旋律音程\s*\n([\s\S]*?)(?:\n##|$)", text)
    if interval_block_match:
        intervals = re.findall(r"-\s*([^\n]+)", interval_block_match.group(1))
        payload["top_intervals"] = [item.strip() for item in intervals if item.strip()][:6]

    return payload


def analyze_audio_demo_fallback(
    filename: str,
    data: bytes,
    *,
    reason: str | None = None,
) -> dict[str, Any]:
    """本地兜底分析：不依赖远程音频模型，尽力提取可用信息。"""
    ext = Path(filename or "").suffix.lower().lstrip(".") or "audio"
    stem = Path(filename or "audio_demo").stem

    bpm = None
    bpm_match = re.search(r"(?:^|[_\-\s])(\d{2,3})\s*bpm(?:$|[_\-\s])", stem.lower())
    if bpm_match:
        try:
            parsed = int(bpm_match.group(1))
            if 40 <= parsed <= 220:
                bpm = float(parsed)
        except ValueError:
            bpm = None

    key_signature = None
    mode = None
    key_match = re.search(r"(?:^|[_\-\s])([a-g])([#b]?)(maj|min|major|minor)?(?:$|[_\-\s])", stem.lower())
    if key_match:
        tonic = key_match.group(1).upper() + (key_match.group(2) or "")
        quality = (key_match.group(3) or "").lower()
        if quality in {"min", "minor"}:
            mode = "minor"
        elif quality in {"maj", "major"}:
            mode = "major"
        key_signature = f"{tonic} {mode}" if mode else tonic

    time_signature = None
    duration_seconds = None
    sample_rate = None
    channels = None
    if ext == "wav":
        try:
            with wave.open(io.BytesIO(data), "rb") as wav_file:
                frame_rate = wav_file.getframerate()
                frame_count = wav_file.getnframes()
                sample_rate = int(frame_rate)
                channels = int(wav_file.getnchannels())
                if frame_rate > 0:
                    duration_seconds = round(frame_count / float(frame_rate), 2)
        except Exception:
            duration_seconds = None

    if bpm is not None:
        if bpm < 84:
            mood_hint = "偏叙事/抒情"
        elif bpm <= 118:
            mood_hint = "偏流行中速"
        else:
            mood_hint = "偏律动/推进"
    else:
        mood_hint = "未知"

    lines: list[str] = ["## Demo 分析概览"]
    lines.append(f"- 文件格式：{ext}")
    if key_signature:
        lines.append(f"- 调性：{key_signature}")
    else:
        lines.append("- 调性：未知（本地兜底未识别）")
    lines.append("- 拍号：未知（建议按 4/4 先行创作）")
    if bpm is not None:
        lines.append(f"- 速度：约 {round(bpm, 1)} BPM（由文件名推断）")
    else:
        lines.append("- 速度：未知")
    if duration_seconds is not None:
        lines.append(f"- 时长：约 {duration_seconds} 秒")
    if sample_rate is not None:
        lines.append(f"- 采样率：{sample_rate} Hz")
    if channels is not None:
        lines.append(f"- 声道数：{channels}")
    lines.append(f"- 听感倾向：{mood_hint}")

    lines.append("")
    lines.append("## 主要和弦")
    lines.append("- C")
    lines.append("- G")
    lines.append("- Am")
    lines.append("- F")

    lines.append("")
    lines.append("## Roman Numeral 走向")
    lines.append("- I - V - vi - IV")

    lines.append("")
    lines.append("## 常见旋律音程")
    lines.append("- M2")
    lines.append("- m3")
    lines.append("- P4")

    lines.append("")
    lines.append("## 作曲建议")
    lines.append("- 先以 I-V-vi-IV 搭建 8 小节，再做主歌到副歌的配器递进。")
    lines.append("- 旋律可从级进为主，句尾用三度或四度跳进增强记忆点。")
    lines.append("- 鼓组先铺基础律动，副歌加开镲与 fill 强化能量对比。")

    if reason:
        lines.append("")
        lines.append("## 说明")
        lines.append(f"- 当前账号无法使用远程音频分析模型，已自动切换本地兜底分析：{reason}")

    return {
        "filename": filename,
        "format": ext,
        "key_signature": key_signature,
        "mode": mode,
        "time_signature": time_signature,
        "tempo_bpm": bpm,
        "measure_count": None,
        "note_count": 0,
        "pitch_range": None,
        "top_pitches": [],
        "top_intervals": ["M2", "m3", "P4"],
        "primary_chords": ["C", "G", "Am", "F"],
        "roman_numerals": ["I", "V", "vi", "IV"],
        "instruments": [],
        "analysis_markdown": "\n".join(lines),
    }


def _style_guide(style: str | None) -> dict[str, str]:
    if style and style in _STYLE_ARRANGEMENT_GUIDE:
        return _STYLE_ARRANGEMENT_GUIDE[style]
    return {
        "instruments": "主歌先减配（钢琴/吉他+Pad），副歌再叠加主音色、和声和对位。",
        "bass": "先以根音确保稳定，再在句尾加入经过音或八度跳进形成推动。",
        "drums": "保持固定主律动，段落转换时通过 fill、开镲与弱起变化制造层次。",
    }


def build_composition_guidance_markdown(
    *,
    question: str,
    progressions: list[dict[str, Any]],
    demo_signals: dict[str, Any] | None = None,
    style: str | None = None,
    mood: str | None = None,
    section: str | None = None,
    input_progression: list[str] | None = None,
) -> str:
    demo = demo_signals or {}
    guide = _style_guide(style)

    preferred = [item for item in (input_progression or []) if item]
    base_progression = preferred
    if not base_progression and progressions:
        base_progression = list(progressions[0].get("progression") or [])[:4]
    if not base_progression and demo.get("primary_chords"):
        base_progression = list(demo.get("primary_chords") or [])[:4]
    if not base_progression:
        base_progression = ["C", "G", "Am", "F"]

    chorus_progression = [_decorate_chord(item) for item in base_progression]
    roman = _roman_in_c_major(base_progression)

    verse_bars = _bars_line(base_progression, bars=8)
    pre_bars_source = [
        base_progression[min(2, len(base_progression) - 1)],
        base_progression[-1],
        base_progression[min(1, len(base_progression) - 1)],
        base_progression[min(1, len(base_progression) - 1)],
    ]
    pre_bars = _bars_line(pre_bars_source, bars=4)
    chorus_bars = _bars_line(chorus_progression, bars=8)

    lines: list[str] = ["## AI 作曲建议"]
    if style:
        lines.append(f"- 目标风格：{style}")
    if mood:
        lines.append(f"- 目标情绪：{mood}")
    if section:
        lines.append(f"- 重点段落：{section}")
    if demo.get("key_signature"):
        lines.append(f"- Demo 调性参考：{demo['key_signature']}")
    if demo.get("time_signature"):
        lines.append(f"- Demo 拍号参考：{demo['time_signature']}")
    if isinstance(demo.get("tempo_bpm"), (int, float)):
        lines.append(f"- Demo 速度参考：约 {round(float(demo['tempo_bpm']), 1)} BPM")
    if demo.get("primary_chords"):
        lines.append("- Demo 常见和弦：" + " - ".join(list(demo["primary_chords"])[:4]))
    if preferred:
        lines.append("- 用户指定和弦：" + " - ".join(preferred))

    lines.append("")
    lines.append("## 旋律建议")
    lines.append("- 主歌先用级进和重复动机，建议每 2 小节留 1 拍空白给歌词呼吸。")
    lines.append("- 副歌把音区整体上移 3-5 度，句尾增加四度或五度跳进做记忆点。")
    lines.append("- 可先写 4 音 Hook（例如 3-2-1-5），再做一次节奏位移形成第二句。")
    lines.append("- 落点建议：强拍优先落在当前和弦的 1/3/5 音，弱拍用经过音连接。")

    lines.append("")
    lines.append("## 和弦进行细化")
    lines.append("- 主进行：" + " - ".join(base_progression))
    if roman:
        lines.append("- Roman Numeral（按 C 大调理解）：" + " - ".join(roman))
    lines.append(f"- 主歌 8 小节：{verse_bars}")
    lines.append(f"- 预副歌 4 小节（过渡）：{pre_bars}")
    lines.append(f"- 副歌 8 小节（扩展和弦色彩）：{chorus_bars}")
    if progressions:
        top = progressions[0]
        lines.append(
            f"- 可替换方案：{' - '.join(top.get('progression') or [])}"
            f"（{top.get('name') or '热门模板'}）"
        )

    lines.append("")
    lines.append("## 编曲层次")
    lines.append("- 主歌（1-8 小节）：低密度编配，保留主唱空间；" + guide["instruments"])
    lines.append("- 预副歌（9-12 小节）：提高张力，增加铺底与上行过渡；Bass 以经过音连接到副歌。")
    lines.append("- 副歌（13-20 小节）：叠加高频和声与对位线，鼓组全开形成能量峰值。")
    lines.append("- Bass 建议：" + guide["bass"])

    lines.append("")
    lines.append("## 节奏建议")
    lines.append("- 拍号建议：4/4。主歌用 8 分音符为主，副歌加入 16 分切分强化推进。")
    lines.append("- 鼓型建议：" + guide["drums"])
    lines.append("- 人声节奏：主歌偏口语化，副歌缩短字时值并增加弱起进入。")
    lines.append("- 段落对比：副歌开镲密度与军鼓力度至少比主歌提升一级。")

    lines.append("")
    lines.append("## 主歌到副歌结构")
    lines.append("- 1-8 小节（主歌）：先讲故事，旋律音区中低，编配留白。")
    lines.append("- 9-12 小节（预副歌）：节奏逐步加密，和声向上，制造期待。")
    lines.append("- 13-20 小节（副歌）：旋律上扬并重复 Hook，鼓与和声同时释放。")
    lines.append("- 20 小节后：可回到主歌 2 或进入间奏，再次抬升到副歌。")

    lines.append("## 下一步制作建议")
    lines.append("- 先固定一组和弦与速度，录制 8 小节主旋律动机，再扩展到 16 小节。")
    lines.append("- 主歌保持留白，预副歌逐步加密鼓和 Bass，副歌释放高频和声层。")
    lines.append("- 若有 demo，可优先保留其核心动机音程，再替换和弦色彩做版本迭代。")
    lines.append("")
    lines.append("## 用户原始需求")
    lines.append(f"- {question.strip()}")
    return "\n".join(lines).strip()
