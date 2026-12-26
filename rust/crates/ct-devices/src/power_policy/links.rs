//! Active-state power management of every `PCIe` link, read where it is decided: the Link Control
//! register in the device's configuration space.
//!
//! Where the kernel controls it (the link's *_aspm and *_pcipm files are there) it is turned off
//! there; where ACPI keeps that control from the kernel, in the register itself, as setpci does.

use std::fs::{self, OpenOptions};
use std::io;
use std::os::unix::fs::FileExt as _;
use std::path::Path;

use ct_sys::exits::{Failure, reason};
use ct_sys::output;

use super::{Action, Row, below, paths};
use crate::sysfs::put;

/// The PCI Express capability's number.
const PCI_EXPRESS: u8 = 0x10;
/// Where its Link Control register stands in it.
const LINK_CONTROL: usize = 0x10;
/// The register's bits for L0s and L1.
const ASPM: u16 = 0x3;
/// The bit of the status register that says there is a list of capabilities.
const HAS_LIST: u8 = 0x10;

/// The Link Control register of a device, and where it is.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct Register {
    at: usize,
    value: u16,
}

/// The register in a configuration space; None without a PCI Express capability, or where only
/// the first 64 bytes may be read.
fn register(space: &[u8]) -> Option<Register> {
    if space.len() < 0x40 || space.get(0x06)? & HAS_LIST == 0 {
        return None;
    }
    let mut pointer = usize::from(space.get(0x34)? & 0xfc);
    let mut seen = Vec::new();
    while pointer != 0 && !seen.contains(&pointer) {
        let at = pointer + LINK_CONTROL;
        let value = <[u8; 2]>::try_from(space.get(at..at + 2)?).ok()?;
        seen.push(pointer);
        if *space.get(pointer)? == PCI_EXPRESS {
            let value = u16::from_le_bytes(value);
            return Some(Register { at, value });
        }
        pointer = usize::from(space.get(pointer + 1)? & 0xfc);
    }
    None
}

fn read(device: &str) -> Option<Register> {
    // A device whose space cannot be read has no link this can judge.
    register(&fs::read(format!("{device}/config")).ok()?)
}

/// Turns it off on a device's end of its link; an error where it does not hold.
fn turn_off(device: &str, register: Register) -> io::Result<()> {
    let named = |kind: &str| match paths(&format!("{device}/link/*_{kind}")) {
        Err(Failure::File { error, .. }) => Err(error),
        found => found.map_err(io::Error::other),
    };
    let mut knobs = named("aspm")?;
    knobs.extend(named("pcipm")?);
    knobs.sort();
    for knob in &knobs {
        put(knob, "0")?;
    }
    if !knobs.is_empty() {
        return Ok(());
    }
    let space = OpenOptions::new()
        .read(true)
        .write(true)
        .open(format!("{device}/config"))?;
    let place = u64::try_from(register.at).unwrap_or(u64::MAX);
    space.write_all_at(&(register.value & !ASPM).to_le_bytes(), place)?;
    if read(device).is_some_and(|register| register.value & ASPM != 0) {
        return Err(io::Error::other("the device keeps it"));
    }
    Ok(())
}

/// The links' row. The far end of a link is set before the port above it: L1 goes off downstream
/// first (drivers/pci/pcie/aspm.c).
pub(super) fn row(sys_root: &str, action: Action) -> Result<Row, Failure> {
    let mut row = Row::new("pcie/aspm");
    let mut devices = paths(&below(sys_root, "bus/pci/devices/*"))?;
    let depth = |device: &String| {
        let whole = fs::canonicalize(device).unwrap_or_else(|_| device.into());
        whole.components().count()
    };
    devices.sort_by_cached_key(|device| std::cmp::Reverse(depth(device)));
    for device in &devices {
        let Some(register) = read(device) else {
            continue;
        };
        row.files += 1;
        if register.value & ASPM == 0 {
            continue;
        }
        row.off += 1;
        let name = Path::new(device).file_name().unwrap_or_default();
        let place = format!("PCIe {} pcie/aspm", name.to_string_lossy());
        if action == Action::Check {
            output::write(&format!("{place}: enabled, wants disabled\n"))?;
            continue;
        }
        match turn_off(device, register) {
            Ok(()) => output::write(&format!("{place}: enabled -> disabled\n"))?,
            // A kernel locked down (Secure Boot) refuses the register.
            Err(error) => row.refuse(&format!("{place}: refused ({})", reason(&error))),
        }
    }
    Ok(row)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A space with power management at 0x80 and PCI Express at 0x40 behind it.
    fn space(aspm: u8) -> Vec<u8> {
        let mut space = vec![0; 256];
        space[0x06] = HAS_LIST;
        space[0x34] = 0x80;
        space[0x80..0x82].copy_from_slice(&[0x01, 0x40]);
        space[0x40] = PCI_EXPRESS;
        space[0x40 + LINK_CONTROL] = aspm;
        space
    }

    #[test]
    fn the_register_is_found_through_the_list() {
        let mut space = space(2);
        assert_eq!(register(&space).map(|register| register.at), Some(0x50));
        assert_eq!(register(&space[..64]), None);
        space[0x81] = 0x80;
        assert_eq!(register(&space), None, "a list in a circle ends");
    }
}
