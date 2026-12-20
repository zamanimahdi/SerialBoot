"""Create independent device keys once. Existing directories are never modified."""
import argparse
from pathlib import Path
from rs485_flasher.crypto import generate_key, key_c_header, key_file_text


def provision(folder: Path) -> None:
    """Write two secret keys and their matching C headers in a new private folder."""
    folder.mkdir(mode=0o700, parents=True, exist_ok=False)
    image = generate_key(256)
    link = generate_key(256)
    for name, value in (("image.key", key_file_text(image)),
                        ("link.key", key_file_text(link)),
                        ("aes_key.h", key_c_header(image)),
                        ("link_key.h", "#pragma once\n#define BL_LINK_KEY {" +
                         ",".join(f"0x{x:02X}" for x in link) + "}\n")):
        with (folder / name).open("x", encoding="utf-8") as file:
            file.write(value)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path(__file__).resolve().parents[1] / "private")
    args = parser.parse_args()
    try:
        provision(args.out)
    except FileExistsError:
        parser.error("Directory already exists. Keep existing keys or specify a NEW --out folder.")
    print("Private keys generated. Back up this directory securely:", args.out)
