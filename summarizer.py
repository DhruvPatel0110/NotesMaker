from pathlib import Path

import requests


RAW_FILE = Path("raw.txt")
NOTES_FILE = Path("notes.txt")
OLLAMA_MODEL = "tinyllama"
OLLAMA_URL = "http://localhost:11434/api/generate"
REQUEST_TIMEOUT = 90
MAX_CHARS_PER_CHUNK = 3500


def log(message: str) -> None:
    print(message, flush=True)


def read_raw_text() -> str:
    if not RAW_FILE.exists():
        raise FileNotFoundError(f"{RAW_FILE} does not exist.")

    text = RAW_FILE.read_text(encoding="utf-8").strip()
    if not text:
        raise ValueError("raw.txt is empty.")

    return text


def split_text(text: str, max_chars: int = MAX_CHARS_PER_CHUNK) -> list[str]:
    paragraphs = [part.strip() for part in text.split("\n\n") if part.strip()]
    if not paragraphs:
        return []

    chunks: list[str] = []
    current_parts: list[str] = []
    current_len = 0

    for paragraph in paragraphs:
        if len(paragraph) > max_chars:
            if current_parts:
                chunks.append("\n\n".join(current_parts))
                current_parts = []
                current_len = 0

            words = paragraph.split()
            piece = ""
            for word in words:
                candidate = word if not piece else f"{piece} {word}"
                if len(candidate) <= max_chars:
                    piece = candidate
                else:
                    chunks.append(piece)
                    piece = word
            if piece:
                chunks.append(piece)
            continue

        separator_len = 2 if current_parts else 0
        if current_len + separator_len + len(paragraph) <= max_chars:
            current_parts.append(paragraph)
            current_len += separator_len + len(paragraph)
        else:
            chunks.append("\n\n".join(current_parts))
            current_parts = [paragraph]
            current_len = len(paragraph)

    if current_parts:
        chunks.append("\n\n".join(current_parts))

    return chunks


def call_ollama(prompt: str) -> str:
    response = requests.post(
        OLLAMA_URL,
        json={
            "model": OLLAMA_MODEL,
            "prompt": prompt,
            "stream": False,
        },
        timeout=REQUEST_TIMEOUT,
    )
    response.raise_for_status()
    data = response.json()

    summary = data.get("response", "").strip()
    if not summary:
        raise ValueError(f"Ollama returned no summary payload: {data}")

    return summary


def summarize_chunk(chunk: str, chunk_number: int, total_chunks: int) -> str:
    prompt = (
        "Turn this lecture transcript into clean study notes.\n"
        "- Use bullet points\n"
        "- Keep important concepts, definitions, and key facts\n"
        "- Remove repetition\n"
        "- Write clearly and simply\n\n"
        f"Transcript chunk {chunk_number} of {total_chunks}:\n"
        f"{chunk}"
    )
    return call_ollama(prompt)


def combine_summaries(partials: list[str]) -> str:
    joined = "\n\n".join(
        f"Chunk {index + 1} notes:\n{summary}"
        for index, summary in enumerate(partials)
    )
    prompt = (
        "Combine these partial lecture notes into one final clean notes sheet.\n"
        "- Use bullet points\n"
        "- Merge duplicate ideas\n"
        "- Keep the most important facts only\n"
        "- Organize the notes clearly\n\n"
        f"{joined}"
    )
    return call_ollama(prompt)


def main() -> None:
    try:
        raw_text = read_raw_text()
    except Exception as exc:
        log(f"Cannot summarize: {exc}")
        return

    chunks = split_text(raw_text)
    if not chunks:
        log("Cannot summarize: raw.txt does not contain usable transcript text.")
        return

    log(f"Summarizing {len(chunks)} transcript chunk(s)...")
    partial_summaries: list[str] = []

    for index, chunk in enumerate(chunks, start=1):
        try:
            log(f"Summarizing chunk {index}/{len(chunks)}")
            partial_summaries.append(summarize_chunk(chunk, index, len(chunks)))
        except Exception as exc:
            log(f"Failed on chunk {index}: {exc}")
            return

    try:
        if len(partial_summaries) == 1:
            final_notes = partial_summaries[0]
        else:
            log("Combining chunk summaries into final notes...")
            final_notes = combine_summaries(partial_summaries)
    except Exception as exc:
        log(f"Failed to build final notes: {exc}")
        return

    NOTES_FILE.write_text(final_notes.strip() + "\n", encoding="utf-8")
    log(f"Done. Notes saved to {NOTES_FILE}")


if __name__ == "__main__":
    main()
