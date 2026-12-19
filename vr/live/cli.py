"""Command-line entry point for the live loopback harness."""

import argparse
import sys
from typing import Optional

import sounddevice as sd

from .devices import (
    find_vb_cable_input,
    find_wasapi_loopback_input,
    get_system_default_output_index,
    hostapi_name_for_device,
    list_devices,
    parse_device_ref,
    resolve_device_index,
)
from .harness import LiveLoopbackHarness
from .mix import StemMixController
from .separator import create_separator


def parse_demucs_segment_arg(value: str) -> Optional[float]:
    value_norm = str(value).strip().lower()
    if value_norm in {"default", "def", "d"}:
        return None

    try:
        seg = float(value)
    except ValueError as exc:
        raise ValueError("--demucs-segment-sec must be 'Default' or a positive number.") from exc

    if seg <= 0:
        raise ValueError("--demucs-segment-sec numeric value must be > 0.")

    return seg


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Windows WASAPI loopback capture and playback harness (Demucs-only)."
    )
    parser.add_argument("--list-devices", action="store_true", help="Print available devices and exit.")
    parser.add_argument("--loopback-device", type=str, default=None, help="Input capture device index or name substring.")
    parser.add_argument("--output-device", type=str, default=None, help="Output playback device index or name substring.")
    parser.add_argument("--samplerate", type=int, default=48000)
    parser.add_argument("--channels", type=int, default=2)
    parser.add_argument("--blocksize", type=int, default=96000)
    parser.add_argument("--latency-buffers", type=int, default=8, help="Queue capacity in blocks.")
    parser.add_argument("--gain", type=float, default=1.0)
    parser.add_argument(
        "--separator",
        choices=["none", "demucs-vocals-inst"],
        default="demucs-vocals-inst",
        help="Separator mode.",
    )
    parser.add_argument(
        "--demucs-model",
        type=str,
        default="htdemucs",
        help="Demucs model name.",
    )
    parser.add_argument(
        "--demucs-device",
        choices=["cpu", "cuda"],
        default="cuda",
        help="Device for Demucs inference.",
    )
    parser.add_argument(
        "--demucs-segment-sec",
        type=str,
        default=2,
        help="Demucs segment size in seconds, or 'Default'.",
    )
    parser.add_argument(
        "--demucs-overlap",
        type=float,
        default=0.0,
        help="Demucs overlap ratio for split inference.",
    )
    parser.add_argument(
        "--demucs-no-loudness-match",
        action="store_true",
        help="Disable Demucs output loudness compensation to input level.",
    )
    parser.add_argument(
        "--vocal-mix",
        type=float,
        default=0.5,
        help="Initial vocal add level in [0.0, 1.0]. 0=instrumental only, 1=mixed (instrumental + vocals).",
    )
    parser.add_argument(
        "--bypass-high-watermark",
        type=int,
        default=6,
        help="Enable separator bypass when capture queue depth reaches this many blocks.",
    )
    parser.add_argument(
        "--bypass-low-watermark",
        type=int,
        default=3,
        help="Disable separator bypass once capture queue depth drops to this many blocks.",
    )
    parser.add_argument(
        "--no-bypass",
        action="store_true",
        help="Disable queue-pressure bypass and always apply separator output.",
    )
    parser.add_argument("--duration", type=float, default=0.0, help="Run duration in seconds. 0 means until Ctrl+C.")
    parser.add_argument("--verbose-interval", type=float, default=2.0)
    args = parser.parse_args()

    try:
        demucs_segment_sec = parse_demucs_segment_arg(args.demucs_segment_sec)
    except ValueError as exc:
        print(str(exc))
        return 1

    if sys.platform != "win32":
        print("This prototype currently targets Windows WASAPI loopback.")
        return 1

    if args.list_devices:
        list_devices()
        return 0

    if "Windows WASAPI" not in [api["name"] for api in sd.query_hostapis()]:
        print("Windows WASAPI host API was not found. Check your PortAudio backend.")
        return 1

    input_device = parse_device_ref(args.loopback_device)
    output_device = parse_device_ref(args.output_device)

    output_index = resolve_device_index(output_device)
    if output_index is None:
        output_index = get_system_default_output_index()

    preferred_input_host = hostapi_name_for_device(output_index)

    input_index = resolve_device_index(input_device)
    if input_index is None:
        input_index = find_vb_cable_input(preferred_host_name=preferred_input_host)

    if input_index is None:
        input_index = find_wasapi_loopback_input(output_index)

    if input_index is None:
        print("No VB-CABLE input or WASAPI loopback input found. Run with --list-devices and pass --loopback-device explicitly.")
        return 1

    input_device = input_index
    output_device = output_index

    devices = sd.query_devices()
    print(f"Selected input [{input_device}]: {devices[input_device]['name']} ({hostapi_name_for_device(input_device)})")
    print(f"Selected output [{output_device}]: {devices[output_device]['name']} ({hostapi_name_for_device(output_device)})")

    separator = create_separator(
        args.separator,
        demucs_model=args.demucs_model,
        demucs_device=args.demucs_device,
        demucs_segment_sec=demucs_segment_sec,
        demucs_overlap=args.demucs_overlap,
        demucs_loudness_match=not args.demucs_no_loudness_match,
    )
    mix_controller = StemMixController(vocal_mix=args.vocal_mix, mode="add-vocals")

    if separator is None:
        print("Separator: none")
    else:
        demucs_seg_display = args.demucs_segment_sec if demucs_segment_sec is None else f"{demucs_segment_sec}"
        print("Separator: demucs-vocals-inst")
        print(
            f"Demucs config: model={args.demucs_model}, device={args.demucs_device}, "
            f"segment_sec={demucs_seg_display}, overlap={args.demucs_overlap}, "
            f"loudness_match={not args.demucs_no_loudness_match}"
        )

    print(f"Bypass mode: {'disabled (always process)' if args.no_bypass else 'enabled (auto queue-pressure bypass)'}")

    vocal_gain, instrumental_gain = mix_controller.get_gains()
    print(
        f"Initial mix: vocal_mix={args.vocal_mix:.2f} "
        f"(vocals={vocal_gain:.2f}, instrumental={instrumental_gain:.2f})"
    )

    harness = LiveLoopbackHarness(
        samplerate=args.samplerate,
        channels=args.channels,
        blocksize=args.blocksize,
        latency_buffers=args.latency_buffers,
        gain=args.gain,
        input_device=input_device,
        output_device=output_device,
        separator=separator,
        mix_controller=mix_controller,
        bypass_high_watermark=args.bypass_high_watermark,
        bypass_low_watermark=args.bypass_low_watermark,
        bypass_enabled=not args.no_bypass,
    )

    print("Starting live loopback harness. Press Ctrl+C to stop.")
    print(harness.format_runtime_stats())

    try:
        harness.run(duration=args.duration, verbose_interval=args.verbose_interval)
    except KeyboardInterrupt:
        print("Stopping...", flush=True)
    finally:
        print(harness.summary())

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
