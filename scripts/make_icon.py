"""Draws the app icon (a ">_" prompt on a dark rounded square) into a PNG.

Uses AppKit, which pywebview already brings in on macOS, so no extra
dependency is needed. Usage: python scripts/make_icon.py out.png
"""

import sys

import AppKit
from Foundation import NSMakeRect

SIZE = 1024


def color(hex_rgb: str) -> AppKit.NSColor:
    r, g, b = (int(hex_rgb[i : i + 2], 16) / 255 for i in (0, 2, 4))
    return AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(r, g, b, 1.0)


def main(out: str) -> None:
    image = AppKit.NSImage.alloc().initWithSize_((SIZE, SIZE))
    image.lockFocus()
    # macOS icons leave a margin around the rounded square (about 10%).
    margin = 100
    box = NSMakeRect(margin, margin, SIZE - 2 * margin, SIZE - 2 * margin)
    color("262624").setFill()
    AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(box, 185, 185).fill()

    font = AppKit.NSFont.monospacedSystemFontOfSize_weight_(400, AppKit.NSFontWeightBold)
    text = AppKit.NSAttributedString.alloc().initWithString_attributes_(
        ">_",
        {AppKit.NSFontAttributeName: font, AppKit.NSForegroundColorAttributeName: color("d97757")},
    )
    w, h = text.size()
    text.drawAtPoint_(((SIZE - w) / 2, (SIZE - h) / 2 + 20))
    image.unlockFocus()

    bitmap = AppKit.NSBitmapImageRep.imageRepWithData_(image.TIFFRepresentation())
    png = bitmap.representationUsingType_properties_(AppKit.NSBitmapImageFileTypePNG, {})
    png.writeToFile_atomically_(out, True)


if __name__ == "__main__":
    main(sys.argv[1])
