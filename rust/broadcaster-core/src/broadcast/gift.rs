//! Display tiers use a platform-reported per-item diamond count, never RMB guesses.
use serde_json::{Value, json};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct GiftTiers([u64; 3]);
impl Default for GiftTiers {
    fn default() -> Self {
        Self([10, 100, 1000])
    }
}
impl GiftTiers {
    pub fn from_config(value: Option<&Value>) -> Option<Self> {
        let Some(value) = value else {
            return Some(Self::default());
        };
        let list = value.as_array()?;
        if list.len() != 3 {
            return None;
        }
        let values = [list[0].as_u64()?, list[1].as_u64()?, list[2].as_u64()?];
        (values[0] > 1
            && values[0] < values[1]
            && values[1] < values[2]
            && values[2] <= 1_000_000_000)
            .then_some(Self(values))
    }
    pub fn definitions(self) -> Value {
        let mut rows = Vec::new();
        for (index, (key, label)) in [
            ("bubble", "泡泡心意"),
            ("starlight", "星光心意"),
            ("tide", "海潮心意"),
            ("whale", "鲸跃心意"),
        ]
        .into_iter()
        .enumerate()
        {
            rows.push(json!({
                "tier":key,
                "label":label,
                "min_price":if index==0 {1} else {self.0[index-1]},
                "max_price":self.0.get(index).map(|n|n-1),
                "unit":"douyin_diamond"
            }));
        }
        Value::Array(rows)
    }
    pub(super) fn receipt(self, unit_price: Option<u64>, quantity: u32) -> Value {
        let (tier, label) = match unit_price {
            None => ("unknown", "未标价"),
            Some(n) if n < self.0[0] => ("bubble", "泡泡心意"),
            Some(n) if n < self.0[1] => ("starlight", "星光心意"),
            Some(n) if n < self.0[2] => ("tide", "海潮心意"),
            Some(_) => ("whale", "鲸跃心意"),
        };
        json!({
            "unit":"douyin_diamond",
            "unit_price":unit_price,
            "quantity":quantity,
            "total":unit_price.map(|n|n*u64::from(quantity)),
            "tier":tier,
            "tier_label":label
        })
    }
}
