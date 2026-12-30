//! The node lines of slurm.conf: what a node has that Slurm's commands do not show.

use std::env;
use std::fs;
use std::path::{Path, PathBuf};

use ct_text::Json;
use ct_text::number::parse_int;
use ct_text::text::{all_digits, lines, words};
use indexmap::IndexMap;

use crate::hosts::hostnames;
use crate::placing::SLURM_DIR;

/// The directory slurmd keeps the files a configless node fetched in.
const FETCHED: &str = "/run/slurm/conf";

/// The slurm.conf Slurm's own commands read here: the file `$SLURM_CONF` names, else the built-in
/// directory's, else the copy of a configless node.
pub fn slurm_conf(slurm_dir: &Path) -> PathBuf {
    if let Some(named) = env::var_os("SLURM_CONF").filter(|named| !named.is_empty()) {
        return named.into();
    }
    let mut places = [slurm_dir, Path::new(FETCHED)]
        .into_iter()
        .map(|directory| directory.join("slurm.conf"));
    let found = places.find(|path| path.exists());
    found.unwrap_or_else(|| slurm_dir.join("slurm.conf"))
}

/// A node line's fields, by their keys in lower case.
type Fields = IndexMap<String, String>;

/// Each node's line, over the DEFAULT lines before it.
pub fn conf_nodes(text: &str) -> IndexMap<String, Fields> {
    let mut out = IndexMap::new();
    let mut default = Fields::new();
    for line in lines(&text.replace("\\\n", " ")) {
        let mut fields: Fields = words(line.split('#').next().unwrap_or_default())
            .into_iter()
            .filter_map(|word| word.split_once('='))
            .map(|(key, value)| (key.to_lowercase(), value.to_owned()))
            .collect();
        let Some(name) = fields.shift_remove("nodename") else {
            continue;
        };
        if name.to_uppercase() == "DEFAULT" {
            default.extend(fields);
            continue;
        }
        let mut own = default.clone();
        own.extend(fields);
        out.extend(hostnames(&name).into_iter().map(|node| (node, own.clone())));
    }
    out
}

/// Puts `def_cpu_per_gpu` and `def_mem_per_cpu` on each node whose line has them (`DefCpuPerGPU`,
/// `DefMemPerCPU`: a Slurm built with roles/slurm's patch nodedefaults).
pub fn own_sizes(nodes: &mut [Json], text: &str) {
    let own = conf_nodes(text);
    for node in nodes {
        let Some(said) = own.get(node.get("name").text()) else {
            continue;
        };
        let size = |key: &str| {
            let said = said.get(key).filter(|said| all_digits(said))?;
            parse_int(said).filter(|&size| size != 0)
        };
        let sizes = [
            ("def_cpu_per_gpu", size("defcpupergpu")),
            ("def_mem_per_cpu", size("defmempercpu")),
        ];
        if let Json::Map(node) = node {
            let sizes = sizes.into_iter();
            node.extend(sizes.filter_map(|(field, size)| Some((field.to_owned(), size?.into()))));
        }
    }
}

/// The slurm.conf read here, "" where there is none.
pub fn text() -> String {
    let read = fs::read(slurm_conf(Path::new(SLURM_DIR))).unwrap_or_default();
    String::from_utf8_lossy(&read).into_owned()
}

#[cfg(test)]
mod tests {
    use super::*;
    use ct_text::json;

    #[test]
    fn a_nodes_own_sizes_are_its_lines_over_the_default_one() {
        let conf = "NodeName=DEFAULT DefMemPerCPU=2528\n\
                    nodename=n[1-2] \\\n defcpupergpu=20 # DefCpuPerGPU=1\n\
                    NodeName=n3 DefMemPerCPU=0\nPartitionName=p Nodes=n4 DefCpuPerGPU=8\n";
        let mut nodes: Vec<Json> = ["n1", "n2", "n3", "n4"]
            .map(|name| json::object([("name", name.into())]))
            .into();
        own_sizes(&mut nodes, conf);
        let said: Vec<_> = nodes
            .iter()
            .map(|node| {
                (
                    node.get("def_cpu_per_gpu").as_int(),
                    node.get("def_mem_per_cpu").as_int(),
                )
            })
            .collect();
        let own = (Some(20), Some(2528));
        assert_eq!(said, [own, own, (None, None), (None, None)]);
    }
}
