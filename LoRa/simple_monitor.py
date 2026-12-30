#!/usr/bin/env python3
# vim:ts=4:sw=4:sts=4:et:ai:si:fdm=marker

"""
Enkel monitor - bare se om det tyter ut noe
"""

import serial
import time

port = "/dev/cu.usbserial-0001"

with serial.Serial(port, 115200, timeout=0.2) as ser:
    print("Lytter — trykk RESET/EN på kortet ...")
    end = time.time() + 30

    while time.time() < end:
        chunk = ser.read(ser.in_waiting or 1)
        if chunk:
            print("HEX:", chunk.hex(" "))
            print("RAW:", repr(chunk))
