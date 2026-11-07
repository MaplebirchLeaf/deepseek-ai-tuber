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
    name_offset: u64,
}
const SPECS: [ClassSpec; 6] = [
    ClassSpec {
        name: "PlayerStore",
        token: 0x0200017b,
        count: 234,
        name_offset: 3529073,
    },
    ClassSpec {
        name: "StoreStation",
        token: 0x02000186,
        count: 11,
        name_offset: 3593993,
    },
    ClassSpec {
        name: "TutorialUIManager",
        token: 0x02000296,
        count: 42,
        name_offset: 3623386,
    },
    ClassSpec {
        name: "RunStats",
        token: 0x0200017c,
        count: 68,
        name_offset: 3669980,
    },
    ClassSpec {
        name: "StoreClientInstance",
        token: 0x020001b0,
        count: 2,
        name_offset: 3496065,
    },
    ClassSpec {
        name: "StoreClient",
        token: 0x020001ae,
        count: 127,
        name_offset: 3693962,
    },
];
#[derive(Debug, Clone)]
pub struct Location {
    pub image: u64,
    pub classes: [u64; 6],
}
impl Location {
    pub fn from_json(value: &Value) -> Option<Self> {
        let classes = value["classes"].as_array()?;
        if classes.len() != SPECS.len() {
            return None;
        }
        let location = Self {
            image: value["image"].as_u64()?,
            classes: [
                classes[0].as_u64()?,
                classes[1].as_u64()?,
                classes[2].as_u64()?,
                classes[3].as_u64()?,
                classes[4].as_u64()?,
                classes[5].as_u64()?,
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
            if p.u64(class + CLASS_NAME)? != self.image + spec.name_offset {
                return Err("metadata_image_mismatch");
            }
        }
        Ok(())
    }
}

pub fn locate(p: &Process) -> Result<Location> {
    let player_offset = SPECS[0].name_offset;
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
        .map(|spec| (image + spec.name_offset).to_le_bytes())
        .collect();
    let finders: Vec<_> = needles.iter().map(memchr::memmem::Finder::new).collect();
    let mut found: [BTreeSet<u64>; 6] = std::array::from_fn(|_| BTreeSet::new());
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
    // Exact #Strings file offsets from the SHA-pinned REV12 metadata rows.
    // These are not managed object offsets or a suffix search for type names.
    match name {
        "storeClient" => return Ok(3693974),
        "clientIntent" => return Ok(3701450),
        "dismissable" => return Ok(3509026),
        _ => {}
    }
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

fn object_reference(
    read_pointer: impl Fn(u64) -> Result<u64>,
    root: u64,
    field: Field,
    class: u64,
) -> Result<Option<(u64, u64)>> {
    if field.kind != 0x12 || field.attrs & 0x10 != 0 {
        return Err("field_type_mismatch");
    }
    let object = read_pointer(root + field.offset)?;
    if object == 0 {
        return Ok(None);
    }
    let vtable = read_pointer(object)?;
    if vtable == 0 || read_pointer(vtable)? != class {
        return Err("invalid_managed_object");
    }
    Ok(Some((object, vtable)))
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
struct ClientReferences {
    current: (u64, u64),
    blueprint: (u64, u64),
}

fn client_references(
    read_pointer: impl Fn(u64) -> Result<u64>,
    root: u64,
    current_field: Field,
    blueprint_field: Field,
    current_class: u64,
    blueprint_class: u64,
) -> Result<Option<ClientReferences>> {
    let Some(current) = object_reference(&read_pointer, root, current_field, current_class)? else {
        return Ok(None);
    };
    let blueprint = object_reference(read_pointer, current.0, blueprint_field, blueprint_class)?
        .ok_or("client_blueprint_unavailable")?;
    Ok(Some(ClientReferences { current, blueprint }))
}

fn client_values(
    read_int: impl Fn(u64) -> Result<i32>,
    read_bool: impl Fn(u64) -> Result<bool>,
    blueprint: Option<u64>,
    intent: Field,
    dismissable: Field,
) -> Result<(Option<i32>, Option<bool>)> {
    let Some(object) = blueprint else {
        return Ok((None, None));
    };
    if intent.kind != 0x11
        || intent.attrs & 0x10 != 0
        || dismissable.kind != 0x02
        || dismissable.attrs & 0x10 != 0
    {
        return Err("field_type_mismatch");
    }
    let intent = read_int(object + intent.offset)?;
    if !(0..=16).contains(&intent) {
        return Err("field_out_of_range");
    }
    Ok((Some(intent), Some(read_bool(object + dismissable.offset)?)))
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
        "runStats",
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
    let stats = fields(
        p,
        location.classes[3],
        location.image,
        SPECS[3],
        &["stockSpent", "itemsSold", "totalSales"],
    )?;
    let root = instance(p, location.classes[0], player["instance"])?;
    let station_root = instance(p, location.classes[1], station["instance"])?;
    let tutorial_root = instance(
        p,
        location.classes[2],
        tutorial["<Instance>k__BackingField"],
    )?;
    let stats_reference = object_reference(
        |address| p.u64(address),
        root,
        player["runStats"],
        location.classes[3],
    )?
    .ok_or("run_stats_unavailable")?;
    let client_fields = fields(
        p,
        location.classes[4],
        location.image,
        SPECS[4],
        &["storeClient"],
    )?;
    let blueprint_fields = fields(
        p,
        location.classes[5],
        location.image,
        SPECS[5],
        &["clientIntent", "dismissable"],
    )?;
    let clients = client_references(
        |address| p.u64(address),
        root,
        player["currentClientInstance"],
        client_fields["storeClient"],
        location.classes[4],
        location.classes[5],
    )?;
    let read = || -> Result<Value> {
        let (client_intent, client_dismissable) = client_values(
            |address| p.i32(address),
            |address| p.boolean(address),
            clients.map(|value| value.blueprint.0),
            blueprint_fields["clientIntent"],
            blueprint_fields["dismissable"],
        )?;
        Ok(json!({
            "cash": int_field(p, root, player["playerCash"], -1_000_000_000, 1_000_000_000, false)?,
            "store_state": int_field(p, root, player["storeState"], 0, 16, true)?,
            "shutter_button_locked": int_field(p, root, player["lockShutterButtonFlag"], 0, 1000, false)? > 0,
            "day": int_field(p, station_root, station["dayCounter"], 0, 365_000, false)?,
            "days_until_rent": int_field(p, root, player["dayUntilRent"], -365_000, 365_000, false)?,
            "days_until_loan": int_field(p, root, player["dayUntilLoan"], -365_000, 365_000, false)?,
            "client_present": clients.is_some(),
            "client_intent": client_intent,
            "client_dismissable": client_dismissable,
            "tutorial_enabled": bool_field(p, root, player["tutorialEnable"])?,
            "tutorial_stage": int_field(p, tutorial_root, tutorial["tutorialStage"], -1, 10_000, false)?,
            "stock_spent": int_field(p, stats_reference.0, stats["stockSpent"], 0, i32::MAX, false)?,
            "items_sold": int_field(p, stats_reference.0, stats["itemsSold"], 0, i32::MAX, false)?,
            "total_sales": int_field(p, stats_reference.0, stats["totalSales"], 0, i32::MAX, false)?,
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
        || object_reference(
            |address| p.u64(address),
            root,
            player["runStats"],
            location.classes[3],
        )? != Some(stats_reference)
        || client_references(
            |address| p.u64(address),
            root,
            player["currentClientInstance"],
            client_fields["storeClient"],
            location.classes[4],
            location.classes[5],
        )? != clients
    {
        return Err("scene_changed_during_read");
    }
    location.verify(p)?;
    p.check_generation()?;
    Ok(first)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn reference(memory: &[(u64, u64)], field: Field) -> Result<(u64, u64)> {
        object_reference(
            |address| {
                memory
                    .iter()
                    .find_map(|(at, value)| (*at == address).then_some(*value))
                    .ok_or("invalid_memory_range")
            },
            0x10000,
            field,
            0x40000,
        )?
        .ok_or("run_stats_unavailable")
    }

    #[test]
    fn run_stats_requires_an_instance_reference_before_any_pointer_read() {
        for field in [
            Field {
                offset: 32,
                kind: 0x08,
                attrs: 0,
            },
            Field {
                offset: 32,
                kind: 0x12,
                attrs: 0x10,
            },
        ] {
            assert_eq!(
                object_reference(
                    |_| panic!("invalid field was dereferenced"),
                    0x10000,
                    field,
                    0x40000
                ),
                Err("field_type_mismatch")
            );
        }
    }

    #[test]
    fn missing_foreign_or_unreadable_run_stats_is_unavailable_instead_of_zero() {
        let field = Field {
            offset: 32,
            kind: 0x12,
            attrs: 0,
        };
        for (memory, error) in [
            (vec![(0x10020, 0)], "run_stats_unavailable"),
            (
                vec![(0x10020, 0x20000), (0x20000, 0)],
                "invalid_managed_object",
            ),
            (
                vec![(0x10020, 0x20000), (0x20000, 0x30000), (0x30000, 0x50000)],
                "invalid_managed_object",
            ),
            (vec![(0x10020, 0x20000)], "invalid_memory_range"),
        ] {
            assert_eq!(reference(&memory, field), Err(error));
        }
    }

    #[test]
    fn run_stats_reference_retains_object_and_vtable_for_the_scene_recheck() {
        let field = Field {
            offset: 32,
            kind: 0x12,
            attrs: 0,
        };
        assert_eq!(
            reference(
                &[(0x10020, 0x20000), (0x20000, 0x30000), (0x30000, 0x40000)],
                field
            ),
            Ok((0x20000, 0x30000))
        );
        assert_eq!(
            reference(
                &[(0x10020, 0x60000), (0x60000, 0x70000), (0x70000, 0x40000)],
                field
            ),
            Ok((0x60000, 0x70000))
        );
    }

    fn client_field(offset: u64, kind: u8) -> Field {
        Field {
            offset,
            kind,
            attrs: 0,
        }
    }

    #[test]
    fn absent_client_produces_two_nulls_without_reading_blueprint_values() {
        assert_eq!(
            client_values(
                |_| panic!("no client has no intent"),
                |_| panic!("no client has no dismissable flag"),
                None,
                client_field(24, 0x11),
                client_field(28, 0x02),
            ),
            Ok((None, None))
        );
        assert_eq!(
            client_references(
                |address| if address == 0x10020 {
                    Ok(0)
                } else {
                    panic!("absent client was dereferenced")
                },
                0x10000,
                client_field(32, 0x12),
                client_field(40, 0x12),
                0x50000,
                0x60000,
            ),
            Ok(None)
        );
    }

    #[test]
    fn client_primitives_require_exact_types_ranges_and_an_entire_valid_pair() {
        for intent in 0..=16 {
            assert_eq!(
                client_values(
                    |_| Ok(intent),
                    |_| Ok(false),
                    Some(0x10000),
                    client_field(24, 0x11),
                    client_field(28, 0x02),
                ),
                Ok((Some(intent), Some(false)))
            );
        }
        for intent in [-1, 17, i32::MAX] {
            assert_eq!(
                client_values(
                    |_| Ok(intent),
                    |_| panic!("invalid intent must fail first"),
                    Some(0x10000),
                    client_field(24, 0x11),
                    client_field(28, 0x02),
                ),
                Err("field_out_of_range")
            );
        }
        for (intent, dismissable) in [
            (client_field(24, 0x08), client_field(28, 0x02)),
            (client_field(24, 0x11), client_field(28, 0x08)),
            (
                Field {
                    attrs: 0x10,
                    ..client_field(24, 0x11)
                },
                client_field(28, 0x02),
            ),
            (
                client_field(24, 0x11),
                Field {
                    attrs: 0x10,
                    ..client_field(28, 0x02)
                },
            ),
        ] {
            assert_eq!(
                client_values(
                    |_| panic!("invalid field was dereferenced"),
                    |_| panic!("invalid field was dereferenced"),
                    Some(0x10000),
                    intent,
                    dismissable,
                ),
                Err("field_type_mismatch")
            );
        }
        assert_eq!(
            client_values(
                |_| Ok(2),
                |_| Err("invalid_boolean"),
                Some(0x10000),
                client_field(24, 0x11),
                client_field(28, 0x02),
            ),
            Err("invalid_boolean")
        );
    }

    #[test]
    fn current_client_and_blueprint_both_require_exact_class_and_reference_identity() {
        let memory = [
            (0x10020, 0x20000),
            (0x20000, 0x30000),
            (0x30000, 0x50000),
            (0x20028, 0x40000),
            (0x40000, 0x70000),
            (0x70000, 0x60000),
        ];
        let read = |address| {
            memory
                .iter()
                .find_map(|(at, value)| (*at == address).then_some(*value))
                .ok_or("invalid_memory_range")
        };
        let refs = client_references(
            read,
            0x10000,
            client_field(32, 0x12),
            client_field(40, 0x12),
            0x50000,
            0x60000,
        )
        .unwrap()
        .unwrap();
        assert_eq!(
            refs,
            ClientReferences {
                current: (0x20000, 0x30000),
                blueprint: (0x40000, 0x70000)
            }
        );
        assert_eq!(
            client_references(
                read,
                0x10000,
                client_field(32, 0x12),
                client_field(40, 0x12),
                0x50000,
                0x80000
            ),
            Err("invalid_managed_object")
        );
        let no_blueprint = |address| {
            if address == 0x20028 {
                Ok(0)
            } else {
                read(address)
            }
        };
        assert_eq!(
            client_references(
                no_blueprint,
                0x10000,
                client_field(32, 0x12),
                client_field(40, 0x12),
                0x50000,
                0x60000
            ),
            Err("client_blueprint_unavailable")
        );
    }
}
