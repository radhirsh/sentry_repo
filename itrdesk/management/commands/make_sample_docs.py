"""Write sample tax PDFs (fictitious data) for demos and tests.

    python manage.py make_sample_docs            -> samples/form16_sample.pdf, samples/ais_sample.pdf,
                                                    samples/form16_locked.pdf (password: abcde1234f01011990)

The PDFs are built by hand (a minimal PDF writer, no extra dependency) so pypdf has real text to
extract. Every page says SAMPLE; the PAN is a dummy.
"""

from pathlib import Path

from django.core.management.base import BaseCommand

FORM16 = [
    "SAMPLE - FICTITIOUS DATA - NOT A REAL CERTIFICATE",
    "FORM NO. 16 - PART B (Annexure)",
    "Certificate under section 203 of the Income-tax Act, 1961 for tax deducted at source on salary",
    "Name and address of the Employer: Example Systems Pvt Ltd, Pune",
    "PAN of the Employee: ABCDE1234F      Assessment Year: 2026-27",
    "Details of Salary Paid and any other income and tax deducted",
    "1. Gross Salary",
    "(a) Salary as per provisions contained in section 17(1)          16,75,000.00",
    "(b) Value of perquisites under section 17(2)                           0.00",
    "(d) Total                                                       16,75,000.00",
    "2. Less: Allowances to the extent exempt under section 10",
    "(e) House rent allowance under section 10(13A)                   2,40,000.00",
    "4. Deductions under section 16",
    "(a) Standard deduction under section 16(ia)                        75,000.00",
    "10. Deductions under Chapter VI-A                 Gross amount   Deductible amount",
    "(a) Deduction in respect of life insurance premia, PF etc. under section 80C   1,82,000.00   1,50,000.00",
    "(d) Deduction in respect of contribution to NPS under section 80CCD(1B)     50,000.00     50,000.00",
    "(e) Deduction in respect of health insurance premia under section 80D       25,000.00     25,000.00",
    "Whether opting out of taxation u/s 115BAC(1A): No",
    "Total tax deducted at source                                     1,24,800.00",
]

AIS = [
    "SAMPLE - FICTITIOUS DATA",
    "Annual Information Statement (AIS)",
    "PAN: ABCDE1234F      Financial Year: 2025-26      Assessment Year: 2026-27",
    "Part B1 - Information relating to tax deducted or collected at source",
    "SFT-016 Interest from savings bank                 Reported value   12,450.00",
    "SFT-016 Interest from deposits                     Reported value   48,000.00",
    "SFT-015 Dividend                                   Reported value    6,500.00",
    "Part B3 - Sale of securities and units of mutual fund",
    "Short term capital gains on listed equity (111A)   Reported value   85,000.00",
    "Long term capital gains on listed equity (112A)    Reported value 2,10,000.00",
    "Total TDS                                                           6,045.00",
]


def _escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def build_pdf(lines: list[str]) -> bytes:
    content = ["BT", "/F1 8 Tf", "11 TL", "40 800 Td"]
    for ln in lines:
        content.append(f"({_escape(ln)}) Tj T*")
    content.append("ET")
    stream = "\n".join(content).encode("latin-1")
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R >> >> "
        b"/Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def write_samples(folder: Path) -> list[Path]:
    from pypdf import PdfReader, PdfWriter

    folder.mkdir(parents=True, exist_ok=True)
    paths = []
    for name, lines in (("form16_sample.pdf", FORM16), ("ais_sample.pdf", AIS)):
        p = folder / name
        p.write_bytes(build_pdf(lines))
        paths.append(p)
    # A password-protected copy, like the real ones (PAN in lower case + date of birth DDMMYYYY).
    writer = PdfWriter(clone_from=PdfReader(folder / "form16_sample.pdf"))
    writer.encrypt("abcde1234f01011990", algorithm="AES-128")
    locked = folder / "form16_locked.pdf"
    with locked.open("wb") as f:
        writer.write(f)
    paths.append(locked)
    return paths


class Command(BaseCommand):
    help = "Write sample Form 16 / AIS PDFs (fictitious) to samples/."

    def handle(self, *args, **options):
        from django.conf import settings

        for p in write_samples(Path(settings.BASE_DIR) / "samples"):
            self.stdout.write(f"wrote {p}")
