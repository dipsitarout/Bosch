"""Curated operational knowledge base for BlueGene/L alert categories.

This is a transparent, rule-based layer (NOT learned from data, NOT an LLM). The
category descriptions follow the alert taxonomy of Oliner & Stearley (DSN 2007);
recommended actions are standard HPC operations practice. At runtime every entry
is paired with the *measured* dominant template of that category so operators
can verify the mapping against evidence.
"""
from __future__ import annotations

SUBSYSTEMS = {
    "memory": "Memory / address translation",
    "cpu": "Processor / machine check",
    "storage": "Parallel file system (Lustre) and I/O",
    "io": "I/O nodes and control daemon (ciod)",
    "network": "Interconnect (torus / tree / link cards)",
    "kernel": "Compute-node kernel / runtime",
    "power": "Power and environmental monitoring",
    "control": "Control system (MMCS / BGLMaster / service network)",
}

_FAMILY_ACTIONS = {
    "memory": [
        "Drain the affected node card from the scheduler before the next job allocation.",
        "Run memory/DDR diagnostics on the reported compute cards; compare correctable-ECC trend against baseline.",
        "If correctable DDR errors were rising beforehand, schedule DIMM/card replacement in the next service window.",
    ],
    "cpu": [
        "Isolate the reporting node(s); run processor diagnostics (machine-check / cache parity).",
        "Check whether the same node card repeatedly reports parity corrections — a leading indicator of hard failure.",
        "Re-route jobs away from the midplane until diagnostics pass.",
    ],
    "storage": [
        "Check health of Lustre servers (OSS/MDS) and the I/O node network path before re-launching jobs.",
        "Hold new job starts on affected partitions until mounts succeed; verify with a test mount from one I/O node.",
        "Correlate with storage-side logs for the same interval to confirm server-side root cause.",
    ],
    "io": [
        "Inspect ciod on the affected I/O nodes; restart the daemon if the control stream is wedged.",
        "Verify the functional network between I/O nodes and front-end/file servers (socket resets, timeouts).",
        "Validate job images/paths — repeated program-image or login failures usually indicate a configuration fault, not hardware.",
    ],
    "network": [
        "Run link-card / torus diagnostics on the reported midplane; check cabling and link chip status.",
        "Watch for spreading receiver/sender errors to adjacent midplanes (spatial propagation).",
        "Reroute or reboot the partition block if link retraining fails.",
    ],
    "kernel": [
        "Collect core files and kernel termination reasons for the job; check if the failure is job-specific or node-specific.",
        "If the same nodes repeat kernel termination across different jobs, treat as hardware and drain them.",
        "Review recent software/firmware changes on the partition.",
    ],
    "power": [
        "Check bulk power modules and environmental sensors for the rack; confirm temperatures and fan status.",
        "Defer job placement on the rack until power telemetry is stable.",
    ],
    "control": [
        "Check MMCS / BGLMaster service processes and the service network; restart failed control daemons.",
        "Confirm the control system can still reach all midplanes before admitting new jobs.",
    ],
}

CATEGORIES: dict[str, dict] = {
    "KERNDTLB": {"family": "memory", "title": "Data TLB error interrupt", "urgency": "high"},
    "KERNSTOR": {"family": "memory", "title": "Data storage interrupt", "urgency": "high"},
    "KERNTLBE": {"family": "memory", "title": "Instruction TLB error", "urgency": "high"},
    "KERNMC": {"family": "cpu", "title": "Machine check interrupt", "urgency": "high"},
    "KERNPAN": {"family": "kernel", "title": "Kernel panic", "urgency": "critical"},
    "KERNRTSP": {"family": "kernel", "title": "Runtime system panic (rts panic)", "urgency": "critical"},
    "KERNRTSA": {"family": "kernel", "title": "Runtime system assertion", "urgency": "high"},
    "KERNTERM": {"family": "kernel", "title": "Kernel terminated", "urgency": "high"},
    "KERNREC": {"family": "network", "title": "Error receiving packet (tree/torus)", "urgency": "high"},
    "KERNMICRO": {"family": "kernel", "title": "Microloader assertion", "urgency": "high"},
    "KERNPROG": {"family": "kernel", "title": "Program interrupt", "urgency": "medium"},
    "KERNFLOAT": {"family": "cpu", "title": "Floating-point exception", "urgency": "medium"},
    "KERNEXT": {"family": "kernel", "title": "External input interrupt", "urgency": "medium"},
    "KERNBIT": {"family": "cpu", "title": "Bit steering / hardware bit error", "urgency": "high"},
    "KERNMNTF": {"family": "storage", "title": "Lustre mount failed", "urgency": "critical"},
    "KERNMNT": {"family": "storage", "title": "File system mount error", "urgency": "high"},
    "KERNSOCK": {"family": "io", "title": "idoproxy communication failure (socket closed)", "urgency": "high"},
    "KERNCON": {"family": "io", "title": "Connection failure", "urgency": "high"},
    "KERNSERV": {"family": "control", "title": "Service / mailbox failure", "urgency": "medium"},
    "KERNNOETH": {"family": "network", "title": "No ethernet link on I/O node", "urgency": "high"},
    "KERNPOW": {"family": "power", "title": "Power deactivated / power-good lost", "urgency": "critical"},
    "APPSEV": {"family": "io", "title": "ciod: error reading message prefix (severe)", "urgency": "high"},
    "APPREAD": {"family": "io", "title": "ciod: failed to read message prefix", "urgency": "high"},
    "APPRES": {"family": "io", "title": "ciod: resource / read error", "urgency": "medium"},
    "APPUNAV": {"family": "io", "title": "ciod: node map unavailable", "urgency": "medium"},
    "APPTO": {"family": "io", "title": "ciod: timeout", "urgency": "medium"},
    "APPOUT": {"family": "storage", "title": "ciod: login / chdir I/O error", "urgency": "medium"},
    "APPBUSY": {"family": "io", "title": "ciod: device or resource busy", "urgency": "medium"},
    "APPCHILD": {"family": "io", "title": "ciod: child process error", "urgency": "medium"},
    "APPALLOC": {"family": "io", "title": "ciod: allocation failure", "urgency": "medium"},
    "APPTORUS": {"family": "network", "title": "Application torus error", "urgency": "high"},
    "LINKIAP": {"family": "network", "title": "Link card IAP failure", "urgency": "high"},
    "LINKDISC": {"family": "network", "title": "Link card discovery failure", "urgency": "high"},
    "LINKPAP": {"family": "network", "title": "Link card PAP failure", "urgency": "high"},
    "LINKBLL": {"family": "network", "title": "Link card BLL failure", "urgency": "high"},
    "MASABNORM": {"family": "control", "title": "BGLMaster: process exited abnormally", "urgency": "high"},
    "MASNORM": {"family": "control", "title": "BGLMaster: process exited normally", "urgency": "low"},
    "MMCS": {"family": "control", "title": "MMCS control-system error", "urgency": "medium"},
    "MONPOW": {"family": "power", "title": "Monitor: power module fault", "urgency": "high"},
    "MONNULL": {"family": "power", "title": "Monitor: null sensor reading", "urgency": "low"},
    "MONILL": {"family": "power", "title": "Monitor: illegal sensor value", "urgency": "medium"},
}

URGENCY_RANK = {"low": 0, "medium": 1, "high": 2, "critical": 3}


def lookup(category: str | None) -> dict:
    entry = CATEGORIES.get(category or "", {"family": "kernel", "title": category or "Unknown", "urgency": "medium"})
    fam = entry["family"]
    return {
        "category": category,
        "title": entry["title"],
        "subsystem": SUBSYSTEMS[fam],
        "family": fam,
        "urgency": entry["urgency"],
        "actions": _FAMILY_ACTIONS[fam],
        "source": "Curated rule base (Oliner & Stearley 2007 taxonomy + HPC operations practice)",
    }
