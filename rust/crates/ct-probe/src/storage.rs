//! The storage package's functions other programs call.

use ct_storage::storage_scale::{
    Fileset, UserQuota, fileset_quota, filesets, filesystem_attributes, records, user_quotas,
};
use ct_storage::{bot_serve, scratch_space};
use ct_text::Json;
use ct_text::json::{Map, object};

use super::{Answer, Call};

fn fileset(fileset: Fileset) -> Json {
    object([
        ("status", fileset.status.into()),
        ("path", fileset.path.into()),
        ("inode_space", fileset.inode_space.into()),
        ("inode_space_owner", fileset.inode_space_owner.into()),
        ("max_inodes", fileset.max_inodes.into()),
        ("alloc_inodes", fileset.alloc_inodes.into()),
        ("comment", fileset.comment.into()),
    ])
}

fn quota(quota: UserQuota) -> Json {
    object([
        ("blockUsage", quota.block_usage.into()),
        ("blockQuota", quota.block_quota.into()),
        ("blockLimit", quota.block_limit.into()),
        ("filesUsage", quota.files_usage.into()),
        ("filesQuota", quota.files_quota.into()),
        ("filesLimit", quota.files_limit.into()),
        ("remarks", quota.remarks.into()),
    ])
}

/// An object of values by name, each made JSON.
fn by_name<V>(values: impl IntoIterator<Item = (String, V)>, json: fn(V) -> Json) -> Json {
    let values = values.into_iter().map(|(name, value)| (name, json(value)));
    Json::Map(values.collect::<Map>())
}

pub(super) fn answer(name: &str, call: &Call<'_>) -> Option<Answer> {
    let text = call.text(0);
    let why = |error: &dyn std::fmt::Display| error.to_string();
    Some(match name {
        "scale_records" => records(text)
            .map(|found| {
                let found = found.into_iter().map(|record| by_name(record, Json::from));
                Json::List(found.collect())
            })
            .map_err(|error| why(&error)),
        "filesets" => filesets(text)
            .map(|found| by_name(found, fileset))
            .map_err(|error| why(&error)),
        "fileset_quota" => fileset_quota(text)
            .map(|limits| {
                object([
                    ("block_soft", limits.block_soft.into()),
                    ("block_hard", limits.block_hard.into()),
                ])
            })
            .map_err(|error| why(&error)),
        "filesystem_attributes" => filesystem_attributes(text)
            .map(|found| by_name(found, Json::from))
            .map_err(|error| why(&error)),
        "user_quotas" => user_quotas(text)
            .map(|found| by_name(found, quota))
            .map_err(|error| why(&error)),
        "client_argv" => {
            let [host, key, user, known_hosts, request] = [0, 1, 2, 3, 4].map(|i| call.text(i));
            Ok(bot_serve::client_argv(host, key, user, known_hosts, request).into())
        }
        "scratch_show" => {
            let top = call
                .at(4)
                .as_int()
                .and_then(|top| usize::try_from(top).ok());
            scratch_space::show(text, call.text(1), call.float(2), call.text(3), top)
                .map(|shown| {
                    let text = String::from_utf8_lossy(&shown.bytes()).into_owned();
                    Json::List(vec![text.into(), 0.into()])
                })
                .map_err(|error| why(&error))
        }
        "removed_units" => {
            let units = scratch_space::removed_units(call.at(0), call.text(1), call.float(2));
            let units = units.map(|units| {
                let units = units.into_iter().map(|unit| {
                    object([
                        ("part", unit.part.into()),
                        ("bytes", unit.bytes.into()),
                        ("files", unit.files.into()),
                    ])
                });
                Json::List(units.collect())
            });
            Ok(units.into())
        }
        "removed_record" => {
            scratch_space::removed_record(call.at(0), call.text(1)).map_err(|error| why(&error))
        }
        _ => return None,
    })
}
