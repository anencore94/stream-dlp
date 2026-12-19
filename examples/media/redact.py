"""Offline, word-level PNG and WAV adapters for StreamRedact."""
import argparse
import io
from pathlib import Path
import wave

from streamredact import Scanner


def selected(words, policy):
    """Keep every matching word's original location, including duplicates."""
    hits = [where for word, where in words if policy.scan_chunks([word.encode()]) is not None]
    if not hits:
        raise ValueError("no recognized word matched; review the source locally")
    return hits


def mask_png(source, policy, tessdata):
    import tesserocr as tess
    from PIL import Image, ImageDraw

    with Image.open(source, formats=["PNG"]) as image:
        if (image.n_frames != 1 or image.mode != "RGB" or "transparency" in image.info
                or image.width * image.height > 16_000_000):
            raise ValueError("expected one opaque RGB PNG up to 16 megapixels")
        # Copy pixels only. Never re-emit an original thumbnail, text chunk or profile.
        clean = Image.new("RGB", image.size)
        clean.paste(image)
    with tess.PyTessBaseAPI(path=str(tessdata), lang="eng", psm=tess.PSM.SPARSE_TEXT) as api:
        api.SetImage(clean)
        api.Recognize()
        if not api.GetUTF8Text().strip():
            raise ValueError("OCR returned no text")
        level = tess.RIL.WORD
        boxes = selected(((item.GetUTF8Text(level), item.BoundingBox(level))
                          for item in tess.iterate_level(api.GetIterator(), level)), policy)
    draw = ImageDraw.Draw(clean)
    for x, y, right, bottom in boxes:
        if not (0 <= x < right <= clean.width and 0 <= y < bottom <= clean.height):
            raise ValueError("invalid OCR box")
        draw.rectangle((x - 5, y - 5, right + 4, bottom + 4), fill="black")
    output = io.BytesIO()
    clean.save(output, format="PNG")
    return output.getvalue(), boxes


def recognize(pcm, digits):
    from pocketsphinx import Decoder

    decoder = Decoder(loglevel="ERROR", frate=100, **({"lm": None} if digits else {}))
    if digits:
        decoder.add_jsgf_string("digits", "#JSGF V1.0; grammar digits; public <num> = "
                               "(zero | one | two | three | four | five | six | seven | eight | nine)+;")
        decoder.activate_search("digits")
    decoder.start_utt()
    decoder.process_raw(pcm, False, True)
    decoder.end_utt()
    # PocketSphinx reports inclusive 10 ms frames. Use half-open sample intervals.
    for seg in decoder.seg() or ():
        if seg.word not in {"<s>", "</s>", "<sil>"}:
            yield seg.word, (seg.start_frame * 160, (seg.end_frame + 1) * 160)


def mute_wav(source, policy, digits=False):
    with wave.open(str(source), "rb") as wav:
        if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, 16000):
            raise ValueError("expected mono 16-bit PCM at 16 kHz")
        frames = wav.getnframes()
        if not 0 < frames <= 60 * 16000:
            raise ValueError("expected a clip of at most 60 seconds")
        pcm = bytearray(wav.readframes(frames))
        if len(pcm) != frames * 2:
            raise ValueError("truncated PCM")
    spans = selected(recognize(bytes(pcm), digits), policy)
    intervals = []
    for start, end in spans:
        if not 0 <= start < end or start >= frames:
            raise ValueError("invalid word timing")
        # Include 100 ms of context on each side to cover estimated boundaries.
        lo, hi = max(0, start - 1600), min(frames, end + 1600)
        pcm[2 * lo:2 * hi] = bytes(2 * (hi - lo))
        intervals.append((lo, hi))
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setparams((1, 2, 16000, frames, "NONE", "not compressed"))
        wav.writeframes(pcm)
    return output.getvalue(), intervals


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--pattern", required=True, action="append", help="one recognized word per scan")
    parser.add_argument("--tessdata", type=Path, help="directory containing eng.traineddata")
    parser.add_argument("--digits", action="store_true", help="restrict WAV recognition to English digits")
    args = parser.parse_args()
    policy = Scanner(args.pattern)
    ext = args.source.suffix.lower()
    if args.output.suffix.lower() != ext:
        parser.error("input and output must have the same extension")
    if ext == ".png" and args.tessdata and not args.digits:
        data, hits = mask_png(args.source, policy, args.tessdata)
    elif ext == ".wav" and not args.tessdata:
        data, hits = mute_wav(args.source, policy, args.digits)
    else:
        parser.error("use PNG with --tessdata or WAV with optional --digits")
    with args.output.open("xb") as f:
        f.write(data)
    print(f"matched words: {len(hits)}. Review the export before sharing.")


if __name__ == "__main__":
    main()
