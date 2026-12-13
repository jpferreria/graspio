#!/usr/bin/env python3
"""CLI demo and status check for GraspIO Cloudio."""

import argparse
import time
from cloudio import Cloudio


def main():
    p = argparse.ArgumentParser(description="GraspIO Cloudio control & status CLI")
    p.add_argument("--status", action="store_true", help="Read sensors, buttons, and display on OLED")
    p.add_argument("--rgb", nargs=3, type=int, metavar=("R", "G", "B"), help="Set RGB LED (0..255)")
    p.add_argument("--oled", nargs="+", metavar="LINE", help="Display lines of text on OLED")
    p.add_argument("--gpo", nargs=2, type=int, metavar=("CH", "VAL"), help="Set GPO X1..X3 (1..3, 0|1)")
    p.add_argument("--servo", type=float, metavar="ANGLE", help="Set servo A1 angle (0..180)")
    p.add_argument("--servo-off", action="store_true", help="Detach servo A1")
    p.add_argument("--beep", type=float, metavar="SEC", help="Short buzzer beep in seconds")
    args = p.parse_args()

    run_status = args.status or not any([
        args.rgb is not None, args.oled is not None, args.gpo is not None,
        args.servo is not None, args.servo_off, args.beep is not None,
    ])

    with Cloudio() as c:
        if args.rgb is not None:
            c.set_rgb(*args.rgb)
            print(f"RGB set to {tuple(args.rgb)}")
        if args.gpo is not None:
            c.set_gpo(args.gpo[0], args.gpo[1])
            print(f"GPO X{args.gpo[0]} set to {1 if args.gpo[1] else 0}")
        if args.servo is not None:
            c.set_servo(angle=args.servo)
            print(f"Servo A1 set to {args.servo} deg")
        if args.servo_off:
            c.detach_servo()
            print("Servo A1 detached")
        if args.beep is not None:
            c.beep(args.beep)
            print(f"Beeped {args.beep}s")
        if args.oled is not None:
            c.oled_text(args.oled)
            print(f"OLED updated: {args.oled}")

        if run_status:
            ver = c.ping()
            c.set_rgb(0, 48, 0)
            temp_raw = c.read_adc(5)
            temp_c = c.read_temp_c()
            light = c.read_light()
            ir = c.read_ir()
            s1, s2, s3 = c.read_s1(), c.read_s2(), c.read_s3()
            sw, gio = c.read_sw(), c.read_gio()
            st = c.status()
            lines = [
                f"CLOUDIO {ver.split()[-1]}",
                f"Temp:{temp_c:.1f}C Light:{light}",
                f"IR:{ir} SW:{int(sw)} GIO:{int(gio)}",
                f"S1:{s1} S2:{s2} S3:{s3}",
                f"GPO:{st["gpo_mask"]} Servo:{int(st["servo_enabled"])}",
            ]
            c.oled_text(lines)
            time.sleep(0.2)
            c.set_rgb(0, 0, 0)
            print(f"Firmware : {ver}")
            print(f"Temp     : {temp_c:.2f} C (raw={temp_raw})")
            print(f"Light    : {light}")
            print(f"IR       : {ir}")
            print(f"S1/S2/S3 : {s1} / {s2} / {s3}")
            print(f"Buttons  : SW={sw}, GIO={gio}")
            print(f"Status   : {st}")


if __name__ == "__main__":
    main()
