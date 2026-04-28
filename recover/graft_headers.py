#!/usr/bin/env python3
"""Extract VPS/SPS/PPS NALs from a donor HEVC Annex-B stream and prepend them
to a target HEVC Annex-B stream that has lost its parameter sets."""
import sys, os

def find_nals(buf):
    """Yield (nal_type, payload_with_header_no_startcode) for each NAL in Annex-B buf."""
    nals = []
    i = 0
    n = len(buf)
    while i < n - 3:
        if buf[i] == 0 and buf[i+1] == 0:
            if buf[i+2] == 1:
                sc = 3
            elif buf[i+2] == 0 and i+3 < n and buf[i+3] == 1:
                sc = 4
            else:
                i += 1
                continue
            start = i + sc
            # find next start code
            j = start + 1
            while j < n - 3:
                if buf[j] == 0 and buf[j+1] == 0 and (buf[j+2] == 1 or (buf[j+2] == 0 and j+3 < n and buf[j+3] == 1)):
                    break
                j += 1
            else:
                j = n
            payload = buf[start:j]
            if payload:
                nal_type = (payload[0] >> 1) & 0x3F
                nals.append((nal_type, bytes(payload)))
            i = j
        else:
            i += 1
    return nals

def main():
    donor_path, target_path, out_path = sys.argv[1], sys.argv[2], sys.argv[3]
    donor = open(donor_path,'rb').read(1<<20)  # first 1 MB is plenty
    nals = find_nals(donor)
    want = {32: None, 33: None, 34: None}
    names = {32:'VPS', 33:'SPS', 34:'PPS'}
    for nt, payload in nals:
        if nt in want and want[nt] is None:
            want[nt] = payload
            print(f"  {names[nt]} ({len(payload)} bytes): {payload[:32].hex(' ')}")
    missing = [names[k] for k,v in want.items() if v is None]
    if missing:
        print(f"ERROR: donor missing {missing}", file=sys.stderr)
        sys.exit(1)

    SC = b'\x00\x00\x00\x01'
    header_blob = SC + want[32] + SC + want[33] + SC + want[34]
    print(f"prepend blob: {len(header_blob)} bytes")

    # Stream-copy target with header prepended
    target_size = os.path.getsize(target_path)
    with open(out_path, 'wb') as out:
        out.write(header_blob)
        with open(target_path,'rb') as src:
            while True:
                buf = src.read(8*1024*1024)
                if not buf:
                    break
                out.write(buf)
    print(f"wrote {out_path}")

if __name__ == '__main__':
    main()
