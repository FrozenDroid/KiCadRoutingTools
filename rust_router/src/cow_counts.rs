//! Reference counts of grid cells, stored in tiles that clones share until
//! one of them writes to a tile (copy-on-write). A clone copies only the tile
//! table, and a route changes the counts in a few tiles.

use rustc_hash::FxHashMap;
use std::sync::Arc;

use crate::types::{pack_xy, unpack_xy};

/// A tile holds the cells of a 64 x 64 square of the grid.
const TILE_SHIFT: i32 = 6;
const TILE_MASK: i32 = (1 << TILE_SHIFT) - 1;
const TILE_CELLS: usize = 1 << (2 * TILE_SHIFT);

#[derive(Clone)]
struct Tile {
    counts: [u16; TILE_CELLS],
    /// The number of cells in `counts` that are nonzero.
    used: u16,
}

/// Map from a packed (gx, gy) cell key to a nonzero count. A tile whose
/// counts all drop to zero is removed.
#[derive(Clone, Default)]
pub struct CowCounts {
    tiles: FxHashMap<u64, Arc<Tile>>,
    len: usize,
}

#[inline]
fn tile_key(key: u64) -> u64 {
    let (gx, gy) = unpack_xy(key);
    pack_xy(gx >> TILE_SHIFT, gy >> TILE_SHIFT)
}

#[inline]
fn cell(key: u64) -> usize {
    let (gx, gy) = unpack_xy(key);
    (((gy & TILE_MASK) << TILE_SHIFT) | (gx & TILE_MASK)) as usize
}

impl CowCounts {
    /// The number of cells with a nonzero count.
    pub fn len(&self) -> usize {
        self.len
    }

    pub fn is_empty(&self) -> bool {
        self.len == 0
    }

    #[inline]
    pub fn get(&self, key: u64) -> Option<u16> {
        let c = self.tiles.get(&tile_key(key))?.counts[cell(key)];
        (c > 0).then_some(c)
    }

    #[inline]
    pub fn contains_key(&self, key: u64) -> bool {
        self.get(key).is_some()
    }

    /// Adds `by` to the count of `key` and returns the count before.
    #[inline]
    pub fn add(&mut self, key: u64, by: u16) -> u16 {
        if by == 0 {
            return self.get(key).unwrap_or(0);
        }
        let shared = self.tiles.entry(tile_key(key)).or_insert_with(|| {
            Arc::new(Tile { counts: [0; TILE_CELLS], used: 0 })
        });
        let tile = Arc::make_mut(shared);
        let i = cell(key);
        let before = tile.counts[i];
        tile.counts[i] = before + by;
        if before == 0 {
            tile.used += 1;
            self.len += 1;
        }
        before
    }

    /// Subtracts one from the count of `key` and returns the count after, or
    /// None when `key` has no count.
    #[inline]
    pub fn decrement(&mut self, key: u64) -> Option<u16> {
        let tk = tile_key(key);
        let shared = self.tiles.get_mut(&tk)?;
        let i = cell(key);
        // Look before writing, so that a miss or the removal of a tile copies
        // no shared tile.
        let before = shared.counts[i];
        if before == 0 {
            return None;
        }
        if before == 1 && shared.used == 1 {
            self.tiles.remove(&tk);
            self.len -= 1;
            return Some(0);
        }
        let tile = Arc::make_mut(shared);
        tile.counts[i] = before - 1;
        if before == 1 {
            tile.used -= 1;
            self.len -= 1;
        }
        Some(before - 1)
    }

    /// Every (key, count) with a nonzero count, tile by tile.
    pub fn iter(&self) -> impl Iterator<Item = (u64, u16)> + '_ {
        self.tiles.iter().flat_map(|(&tk, t)| {
            let (tx, ty) = unpack_xy(tk);
            t.counts.iter().enumerate().filter(|&(_, &c)| c > 0).map(move |(i, &c)| {
                let i = i as i32;
                let gx = (tx << TILE_SHIFT) | (i & TILE_MASK);
                let gy = (ty << TILE_SHIFT) | (i >> TILE_SHIFT);
                (pack_xy(gx, gy), c)
            })
        })
    }

    pub fn keys(&self) -> impl Iterator<Item = u64> + '_ {
        self.iter().map(|(k, _)| k)
    }

    pub fn values(&self) -> impl Iterator<Item = u16> + '_ {
        self.iter().map(|(_, c)| c)
    }

    pub fn clear(&mut self) {
        self.tiles.clear();
        self.len = 0;
    }

    pub fn shrink_to_fit(&mut self) {
        self.tiles.shrink_to_fit();
    }
}

impl FromIterator<(u64, u16)> for CowCounts {
    fn from_iter<I: IntoIterator<Item = (u64, u16)>>(iter: I) -> Self {
        let mut m = CowCounts::default();
        for (k, c) in iter {
            m.add(k, c);
        }
        m
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn counts_like_a_hash_map() {
        let mut m = CowCounts::default();
        let a = pack_xy(-3, 70);
        let b = pack_xy(200, -1);
        assert_eq!(m.add(a, 1), 0);
        assert_eq!(m.add(a, 2), 1);
        assert_eq!(m.add(b, 1), 0);
        assert_eq!(m.len(), 2);
        assert_eq!(m.get(a), Some(3));
        assert_eq!(m.decrement(a), Some(2));
        assert_eq!(m.decrement(b), Some(0));
        assert_eq!(m.decrement(b), None);
        assert!(!m.contains_key(b));
        assert_eq!(m.len(), 1);
        assert_eq!(m.iter().collect::<Vec<_>>(), vec![(a, 2)]);
    }

    /// Random adds and decrements on a map and its clone, near tile edges,
    /// checked against one plain FxHashMap per side.
    #[test]
    fn matches_a_hash_map_model() {
        let mut seed: u64 = 0x9e37_79b9_7f4a_7c15;
        let mut next = move || {
            seed ^= seed << 13;
            seed ^= seed >> 7;
            seed ^= seed << 17;
            seed
        };
        let coords = [-129, -65, -64, -63, -1, 0, 1, 63, 64, 65, i32::MIN, i32::MAX];
        let mut maps = [CowCounts::default(), CowCounts::default()];
        let mut models: [FxHashMap<u64, u16>; 2] = Default::default();
        for step in 0..20_000 {
            if step % 1000 == 0 {
                maps[1] = maps[0].clone();
                models[1] = models[0].clone();
            }
            let side = (next() % 2) as usize;
            let key = pack_xy(coords[(next() % 12) as usize], coords[(next() % 12) as usize]);
            if next() % 2 == 0 {
                let by = (next() % 3) as u16;
                let before = models[side].get(&key).copied().unwrap_or(0);
                if by > 0 {
                    models[side].insert(key, before + by);
                }
                assert_eq!(maps[side].add(key, by), before);
            } else {
                let after = match models[side].get(&key).copied() {
                    None => None,
                    Some(1) => {
                        models[side].remove(&key);
                        Some(0)
                    }
                    Some(c) => {
                        models[side].insert(key, c - 1);
                        Some(c - 1)
                    }
                };
                assert_eq!(maps[side].decrement(key), after);
            }
            for s in 0..2 {
                assert_eq!(maps[s].len(), models[s].len());
                assert_eq!(maps[s].get(key), models[s].get(&key).copied());
                // A full comparison scans every tile, too slow for every step.
                if step % 50 != 49 {
                    continue;
                }
                let mut got: Vec<_> = maps[s].iter().collect();
                got.sort_unstable();
                let mut want: Vec<_> = models[s].iter().map(|(&k, &c)| (k, c)).collect();
                want.sort_unstable();
                assert_eq!(got, want);
                for t in maps[s].tiles.values() {
                    assert!(t.used > 0);
                    assert_eq!(t.used as usize, t.counts.iter().filter(|&&c| c > 0).count());
                }
            }
        }
    }

    #[test]
    fn a_clone_does_not_see_the_other_side_write() {
        let mut base = CowCounts::default();
        for x in 0..200 {
            base.add(pack_xy(x, x), 1);
        }
        let mut clone = base.clone();
        clone.add(pack_xy(5, 5), 1);
        clone.decrement(pack_xy(100, 100));
        clone.add(pack_xy(-50, 7), 1);
        base.decrement(pack_xy(6, 6));

        assert_eq!(base.get(pack_xy(5, 5)), Some(1));
        assert_eq!(base.get(pack_xy(100, 100)), Some(1));
        assert_eq!(base.get(pack_xy(-50, 7)), None);
        assert_eq!(base.get(pack_xy(6, 6)), None);
        assert_eq!(base.len(), 199);

        assert_eq!(clone.get(pack_xy(5, 5)), Some(2));
        assert_eq!(clone.get(pack_xy(100, 100)), None);
        assert_eq!(clone.get(pack_xy(-50, 7)), Some(1));
        assert_eq!(clone.get(pack_xy(6, 6)), Some(1));
        assert_eq!(clone.len(), 200);
    }
}
