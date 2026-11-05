// SPDX-License-Identifier: GPL-3.0-only
// Copyright (C) 2026 maplebirchleaf
//! A pinned Mono layout projection, reconstructed from shipped getter machine code.
//! It never invokes Mono or game methods. Only named fields below are returned.
use crate::process::{Process, Result};
use serde_json::{Value, json};
use std::collections::{BTreeMap, BTreeSet};

const CLASS_NAME: u64 = 0x48;
const CLASS_IMAGE: u64 = 0x40;
const CLASS_TOKEN: u64 = 0x58;
const CLASS_FIELDS: u64 = 0x98;
const CLASS_RUNTIME: u64 = 0xd0;
const CLASS_FIELD_COUNT: u64 = 0x100;
const SCAN_LIMIT: u64 = 512 * 1024 * 1024;
const CHUNK: usize = 1024 * 1024;

#[derive(Clone, Copy)]
struct ClassSpec {
    name: &'static str,
    token: i32,
    count: i32,
}
const SPECS: [ClassSpec; 3] = [
    ClassSpec {
        name: "PlayerStore",
        token: 0x02000178,
        count: 232,
    },
    ClassSpec {
        name: "StoreStation",
        token: 0x02000183,
        count: 11,
    },
    ClassSpec {
        name: "TutorialUIManager",
        token: 0x02000290,
        count: 42,
    },
];
#[derive(Debug, Clone)]
pub struct Location {
    pub image: u64,
    pub classes: [u64; 3],
}
impl Location {
    pub fn from_json(value: &Value) -> Option<Self> {
        let classes = value["classes"].as_array()?;
        if classes.len() != 3 {
            return None;
        }
        let location = Self {
            image: value["image"].as_u64()?,
            classes: [
                classes[0].as_u64()?,
                classes[1].as_u64()?,
                classes[2].as_u64()?,
            ],
        };
        if !valid_pointer(location.image) || location.classes.iter().any(|&p| !valid_pointer(p)) {
            return None;
        }
        Some(location)
    }
    pub fn to_json(&self) -> Value {
        json!({"image": self.image, "classes": self.classes})
    }
    pub fn verify(&self, p: &Process) -> Result<()> {
        if !p.raw_image_matches(self.image) {
            return Err("live_image_changed");
        }
        let common_image = p.u64(self.classes[0] + CLASS_IMAGE)?;
        if common_image == 0 {
            return Err("metadata_unavailable");
        }
        for (&class, spec) in self.classes.iter().zip(SPECS) {
            if p.i32(class + CLASS_TOKEN)? != spec.token
                || p.i32(class + CLASS_FIELD_COUNT)? != spec.count
                || p.u64(class + CLASS_IMAGE)? != common_image
                || !p.name_equals(p.u64(class + CLASS_NAME)?, spec.name)
                || !p.name_equals(p.u64(class + 0x50)?, "")
            {
                return Err("metadata_changed");
            }
            // The class name must point into the independently verified raw image.
            if p.u64(class + CLASS_NAME)? != self.image + string_offset(&p.assembly, spec.name)? {
                return Err("metadata_image_mismatch");
            }
        }
        Ok(())
    }
}

pub fn locate(p: &Process) -> Result<Location> {
    let player_offset = string_offset(&p.assembly, "PlayerStore")?;
    let mut raw_images = BTreeSet::new();
    let mut scanned = 0;
    for map in p.maps.iter().filter(|m| m.discovery_region()) {
        scanned += map.end - map.start;
        if scanned > SCAN_LIMIT {
            return Err("discovery_budget_exceeded");
        }
        for at in (map.start..map.end).step_by(CHUNK - 256) {
            let bytes = p.read(at, ((map.end - at) as usize).min(CHUNK))?;
            for offset in memchr::memmem::find_iter(&bytes, b"PlayerStore\0") {
                let Some(image) = (at + offset as u64).checked_sub(player_offset) else {
                    continue;
                };
                if p.raw_image_matches(image) {
                    raw_images.insert(image);
                }
            }
        }
    }
    if raw_images.len() != 1 {
        return Err("ambiguous_live_image");
    }
    let image = *raw_images.first().ok_or("metadata_unavailable")?;
    p.verify_image_digest(image)?;
    let needles: Vec<_> = SPECS
        .iter()
        .map(|spec| Ok((image + string_offset(&p.assembly, spec.name)?).to_le_bytes()))
        .collect::<Result<_>>()?;
    let finders: Vec<_> = needles.iter().map(memchr::memmem::Finder::new).collect();
    let mut found: [BTreeSet<u64>; 3] = std::array::from_fn(|_| BTreeSet::new());
    scanned = 0;
    for map in p.maps.iter().filter(|m| m.discovery_region() && m.writable) {
        scanned += map.end - map.start;
        if scanned > SCAN_LIMIT {
            return Err("discovery_budget_exceeded");
        }
        for at in (map.start..map.end).step_by(CHUNK - 256) {
            let bytes = p.read(at, ((map.end - at) as usize).min(CHUNK))?;
            for (index, finder) in finders.iter().enumerate() {
                for offset in finder.find_iter(&bytes) {
                    let Some(class) = (at + offset as u64).checked_sub(CLASS_NAME) else {
                        continue;
                    };
                    if class & 7 == 0
                        && p.i32(class + CLASS_TOKEN).ok() == Some(SPECS[index].token)
                        && p.i32(class + CLASS_FIELD_COUNT).ok() == Some(SPECS[index].count)
                    {
                        found[index].insert(class);
                    }
                }
            }
        }
    }
    if found.iter().any(|v| v.len() != 1) {
        return Err("ambiguous_game_class");
    }
    let location = Location {
        image,
        classes: std::array::from_fn(|i| *found[i].first().expect("length checked")),
    };
    location.verify(p)?;
    Ok(location)
}
fn valid_pointer(p: u64) -> bool {
    (0x10000..0x1_0000_0000).contains(&p) && p & 7 == 0
}
fn string_offset(image: &[u8], name: &str) -> Result<u64> {
    let mut bytes = name.as_bytes().to_vec();
    bytes.push(0);
    memchr::memmem::find(image, &bytes)
        .map(|v| v as u64)
        .ok_or("field_name_missing")
}

#[derive(Clone, Copy)]
struct Field {
    offset: u64,
    kind: u8,
    attrs: u16,
}
fn fields(
    p: &Process,
    class: u64,
    image: u64,
    spec: ClassSpec,
    names: &[&str],
) -> Result<BTreeMap<String, Field>> {
    let wanted: BTreeMap<u64, &str> = names
        .iter()
        .map(|name| Ok((image + string_offset(&p.assembly, name)?, *name)))
        .collect::<Result<_>>()?;
    let base = p.u64(class + CLASS_FIELDS)?;
    let table = p.read(base, spec.count as usize * 32)?;
    let mut found = BTreeMap::new();
    for f in table.chunks_exact(32) {
        let name_address = u64::from_le_bytes(f[8..16].try_into().map_err(|_| "metadata_changed")?);
        let Some(&name) = wanted.get(&name_address) else {
            continue;
        };
        let parent = u64::from_le_bytes(f[16..24].try_into().map_err(|_| "metadata_changed")?);
        let offset = i32::from_le_bytes(f[24..28].try_into().map_err(|_| "metadata_changed")?);
        if parent != class || !(0..8192).contains(&offset) {
            return Err("invalid_field_layout");
        }
        let mono_type = u64::from_le_bytes(f[..8].try_into().map_err(|_| "metadata_changed")?);
        if !(0x10000..0x0000_7fff_ffff_0000).contains(&mono_type) {
            return Err("invalid_pointer");
        }
        let info = p.read(mono_type + 8, 4)?;
        let attrs = u16::from_le_bytes(info[..2].try_into().map_err(|_| "metadata_changed")?);
        if found
            .insert(
                name.to_owned(),
                Field {
                    offset: offset as u64,
                    kind: info[2],
                    attrs,
                },
            )
            .is_some()
        {
            return Err("ambiguous_field");
        }
    }
    if found.len() != names.len() {
        return Err("field_not_initialized");
    }
    Ok(found)
}
fn instance(p: &Process, class: u64, field: Field) -> Result<u64> {
    if field.attrs & 0x10 == 0 || field.kind != 0x12 {
        return Err("invalid_singleton_field");
    }
    let info = p.u64(class + CLASS_RUNTIME)?;
    let max_domain = p.read(info, 2)?;
    let max_domain = u16::from_le_bytes(max_domain.try_into().map_err(|_| "metadata_changed")?);
    if max_domain > 16 {
        return Err("invalid_domain_count");
    }
    let slots = p.i32(class + 0x5c)?;
    if !(0..256).contains(&slots) {
        return Err("invalid_vtable");
    }
    let mut objects = BTreeSet::new();
    for domain in 0..=max_domain {
        let vtable = p.u64(info + 8 + u64::from(domain) * 8)?;
        if vtable == 0 {
            continue;
        }
        if p.u64(vtable)? != class || p.read(vtable + 0x30, 1)?[0] & 4 == 0 {
            continue;
        }
        let static_data = p.u64(vtable + 0x48 + slots as u64 * 8)?;
        let object = p.u64(static_data + field.offset)?;
        if object == 0 {
            continue;
        }
        if p.u64(object)? != vtable {
            return Err("invalid_singleton_object");
        }
        objects.insert(object);
    }
    if objects.len() != 1 {
        return Err("singleton_unavailable");
    }
    Ok(*objects.first().ok_or("singleton_unavailable")?)
}
fn int_field(p: &Process, object: u64, f: Field, min: i32, max: i32, enum_ok: bool) -> Result<i32> {
    if f.attrs & 0x10 != 0 || (f.kind != 0x08 && !(enum_ok && f.kind == 0x11)) {
        return Err("field_type_mismatch");
    }
    let value = p.i32(object + f.offset)?;
    if !(min..=max).contains(&value) {
        return Err("field_out_of_range");
    }
    Ok(value)
}
fn bool_field(p: &Process, object: u64, f: Field) -> Result<bool> {
    if f.attrs & 0x10 != 0 || f.kind != 0x02 {
        return Err("field_type_mismatch");
    }
    p.boolean(object + f.offset)
}

pub fn snapshot(p: &Process, location: &Location) -> Result<Value> {
    location.verify(p)?;
    let player_names = [
        "instance",
        "playerCash",
        "storeState",
        "lockShutterButtonFlag",
        "dayUntilRent",
        "dayUntilLoan",
        "currentClientInstance",
        "tutorialEnable",
    ];
    let player = fields(
        p,
        location.classes[0],
        location.image,
        SPECS[0],
        &player_names,
    )?;
    let station = fields(
        p,
        location.classes[1],
        location.image,
        SPECS[1],
        &["instance", "dayCounter"],
    )?;
    let tutorial = fields(
        p,
        location.classes[2],
        location.image,
        SPECS[2],
        &["<Instance>k__BackingField", "tutorialStage"],
    )?;
    let root = instance(p, location.classes[0], player["instance"])?;
    let station_root = instance(p, location.classes[1], station["instance"])?;
    let tutorial_root = instance(
        p,
        location.classes[2],
        tutorial["<Instance>k__BackingField"],
    )?;
    let read = || -> Result<Value> {
        let client_field = player["currentClientInstance"];
        if client_field.kind != 0x12 || client_field.attrs & 0x10 != 0 {
            return Err("field_type_mismatch");
        }
        let client = p.u64(root + client_field.offset)?;
        if client != 0 {
            // A presence flag must be a managed object from the same image; not a stray number.
            let client_class = p.u64(p.u64(client)?)?;
            if p.i32(client_class + CLASS_TOKEN)? != 0x020001ac
                || !p.name_equals(p.u64(client_class + CLASS_NAME)?, "StoreClientInstance")
                || p.u64(client_class + CLASS_IMAGE)? != p.u64(location.classes[0] + CLASS_IMAGE)?
            {
                return Err("invalid_client_object");
            }
        }
        Ok(json!({
            "cash": int_field(p, root, player["playerCash"], -1_000_000_000, 1_000_000_000, false)?,
            "store_state": int_field(p, root, player["storeState"], 0, 16, true)?,
            "shutter_button_locked": int_field(p, root, player["lockShutterButtonFlag"], 0, 1000, false)? > 0,
            "day": int_field(p, station_root, station["dayCounter"], 0, 365_000, false)?,
            "days_until_rent": int_field(p, root, player["dayUntilRent"], -365_000, 365_000, false)?,
            "days_until_loan": int_field(p, root, player["dayUntilLoan"], -365_000, 365_000, false)?,
            "client_present": client != 0,
            "tutorial_enabled": bool_field(p, root, player["tutorialEnable"])?,
            "tutorial_stage": int_field(p, tutorial_root, tutorial["tutorialStage"], -1, 10_000, false)?,
        }))
    };
    let first = read()?;
    let second = read()?;
    if first != second {
        return Err("state_changed_during_read");
    }
    if instance(p, location.classes[0], player["instance"])? != root
        || instance(p, location.classes[1], station["instance"])? != station_root
        || instance(
            p,
            location.classes[2],
            tutorial["<Instance>k__BackingField"],
        )? != tutorial_root
    {
        return Err("scene_changed_during_read");
    }
    location.verify(p)?;
    p.check_generation()?;
    Ok(first)
}
