#!/usr/bin/env python3

import serial

with serial.Serial('/dev/cu.usbserial-0001', 115200, timeout=5) as ser:
    print(ser.read(4096).hex(' '))

