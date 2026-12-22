"""Generate a soft-blue icon from the original EmberOS flame."""
import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0,str(ROOT))

from emberos.desktop_control import flame_icon


def generate_icon(output=ROOT / "assets" / "icon.ico"):
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    icon = flame_icon()
    icon.save(output,format="ICO",sizes=[(size,size) for size in (16,32,48,64,128,256)])
    print(f"Icon saved to {output}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output",nargs="?",type=Path,default=ROOT / "assets" / "icon.ico")
    generate_icon(parser.parse_args().output)
