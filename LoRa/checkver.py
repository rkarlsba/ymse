#!/usr/bin/env python3
# vim:ts=4:sw=4:sts=4:et:ai:si:fdm=marker

"""
Sjekke versjon av MeshCore KISS, kanskje. Dette er fra en KI og jeg stoler ikke helt på den
"""

import serial
import sys

port = "/dev/cu.usbserial-0001"

try:
    with serial.Serial(port, 115200, timeout=5) as ser:
        data = ser.read(4096)

        if not data:
            print("Ingen data mottatt innen 5 sekunder", file=sys.stderr)
            sys.exit(1)

        print(data.hex(" "))

except serial.SerialException as e:
    print(f"Serieportfeil: {e}", file=sys.stderr)
    sys.exit(1)

