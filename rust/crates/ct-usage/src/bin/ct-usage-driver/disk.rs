//! The calls of the disk report.

use ct_site::facts::Site;
use ct_text::Json;
use ct_text::i18n::Language;
use ct_text::json::object;
use ct_usage::disk_report::{
    Described, Entry, Holder, Part, Place, Purge, Removed, Report, Row, change, consequences,
    over_warn, projects_owned, purge_told_at, purge_told_metrics, starts_text,
};
use indexmap::IndexMap;

use super::{Answer, Call};

fn texts<const N: usize>(texts: [&str; N]) -> Vec<Json> {
    texts.map(Json::from).to_vec()
}

fn place(place: &Place) -> Vec<Json> {
    texts([&place.host, &place.filesystem])
}

fn holder(holder: &Holder) -> Vec<Json> {
    texts([&holder.place.host, &holder.place.filesystem, &holder.name])
}

fn with(mut keys: Vec<Json>, more: impl IntoIterator<Item = Json>) -> Json {
    keys.extend(more);
    Json::List(keys)
}

fn entry(entry: &Entry) -> Json {
    object([
        ("used", entry.used.into()),
        ("before", entry.before.into()),
        ("warn", entry.warn.into()),
        ("hard", entry.hard.into()),
        ("inodes", entry.inodes.into()),
        ("inode_warn", entry.inode_warn.into()),
        ("inode_hard", entry.inode_hard.into()),
        ("from", entry.from.into()),
        ("shared", entry.shared.into()),
    ])
}

/// Every level it is past.
fn passed(entry: &Entry) -> Json {
    let past = entry.past().into_iter().map(|past| {
        let (what, kind) = (past.what.name(), past.kind.name());
        Json::List(vec![
            what.into(),
            past.used.into(),
            past.level.into(),
            kind.into(),
        ])
    });
    Json::List(past.collect())
}

fn holders(holders: &IndexMap<Holder, Entry>) -> Json {
    let each = holders.iter().map(|(who, held)| {
        with(
            holder(who),
            [entry(held), held.is_limited().into(), passed(held)],
        )
    });
    Json::List(each.collect())
}

fn part(part: &Part) -> Json {
    object([
        ("part", part.part.as_str().into()),
        ("owner", part.owner.as_str().into()),
        ("held", part.held.as_str().into()),
        ("bytes", part.bytes.into()),
    ])
}

fn in_words(row: &Row<'_>, language: Language) -> Json {
    let Described {
        place,
        amount,
        state,
    } = row.describe(language);
    Json::List(vec![
        place.into(),
        amount.into(),
        state.into(),
        row.is_at_hard().into(),
        row.overage(language).into(),
    ])
}

fn report(call: &Call<'_>) -> Answer {
    let site = Site::load();
    let report = Report::collect(
        &call.prometheus(0),
        call.float(1),
        call.at(2).as_float(),
        &site,
    );
    let Some(report) = report.map_err(|why| why.0)? else {
        return Ok(Json::Null);
    };
    let disks = report.disks.iter().map(|(at, disk)| {
        let figures = [disk.size, disk.free, disk.free_before];
        with(place(at), figures.map(Json::from))
    });
    let mut owners: Vec<(&Holder, &Vec<String>)> = report.owners.iter().collect();
    owners.sort();
    let owners = owners.into_iter().map(|(who, owners)| {
        let owners = owners.iter().map(|owner| owner.as_str().into());
        with(holder(who), [Json::List(owners.collect())])
    });
    let parts = report
        .parts
        .iter()
        .map(|(who, parts)| with(holder(who), [Json::List(parts.iter().map(part).collect())]));
    let cleanup = report.cleanup.iter().map(|(at, folders)| {
        let folders = folders.iter().map(|folder| {
            object([
                ("path", folder.path.as_str().into()),
                ("user", folder.user.as_str().into()),
                ("bytes", folder.bytes.into()),
                ("unused_days", folder.unused_days.into()),
            ])
        });
        with(place(at), [Json::List(folders.collect())])
    });
    let past = over_warn(&report).into_iter().map(|row| {
        Json::List(vec![
            row.key().into(),
            in_words(&row, Language::Korean),
            in_words(&row, Language::English),
            row.is_told().into(),
            row.message(false).into(),
            row.message(true).into(),
        ])
    });
    let owned = projects_owned(&report, None).into_iter().map(|row| {
        let text = row.project_message(&report);
        Json::List(vec![row.key().into(), row.is_told().into(), text.into()])
    });
    let user = call.text(3);
    let owned_by = projects_owned(&report, Some(user));
    let announced = report.announced(&site).into_iter();
    let announced = announced.map(|(from, places)| format!("- {} from {from}", places.join(", ")));
    let users_on = report.disks.keys().map(|at| {
        let users = report.users_on(at).into_iter();
        Json::List(users.map(|(user, _)| user.into()).collect())
    });
    let places =
        |places: &[Place]| Json::List(places.iter().map(|at| Json::List(place(at))).collect());
    Ok(object([
        ("now", report.now.into()),
        ("disks", Json::List(disks.collect())),
        ("hidden", places(&report.hidden)),
        ("users", holders(&report.users)),
        ("projects", holders(&report.projects)),
        ("owners", Json::List(owners.collect())),
        ("parts", Json::List(parts.collect())),
        (
            "reported",
            Json::Map(
                report
                    .reported
                    .iter()
                    .map(|(host, at)| (host.clone(), (*at).into()))
                    .collect(),
            ),
        ),
        ("cleanup", Json::List(cleanup.collect())),
        ("shared", places(&report.shared)),
        ("past", Json::List(past.collect())),
        ("owned", Json::List(owned.collect())),
        (
            "owned_by",
            Json::List(owned_by.iter().map(|row| row.key().into()).collect()),
        ),
        ("announced", announced.collect::<Vec<_>>().join("\n").into()),
        ("users_on", Json::List(users_on.collect())),
    ]))
}

/// The daily report as it is posted.
fn card(call: &Call<'_>) -> Answer {
    let site = Site::load();
    let report = Report::collect(
        &call.prometheus(0),
        call.float(1),
        call.at(2).as_float(),
        &site,
    );
    let Some(report) = report.map_err(|why| why.0)? else {
        return Ok(Json::Null);
    };
    let people = call.at(4).items().iter();
    let people = people.map(|person| person.text().to_owned()).collect();
    let card = report
        .card(call.text(3), &people, call.whole(5), &site)
        .map_err(|why| why.to_string())?;
    let pages = card.thread.into_iter();
    let pages = pages.map(|page| Json::List(vec![page.text.into(), Json::List(page.blocks)]));
    let pages = Json::List(pages.collect());
    Ok(Json::List(vec![
        card.text.into(),
        Json::List(card.blocks),
        pages,
    ]))
}

fn purge(call: &Call<'_>) -> Answer {
    let found = Purge::collect(&call.prometheus(0)).map_err(|why| why.0)?;
    let each = found.iter().map(|(person, purge)| {
        let fields = object([
            ("files", purge.files.into()),
            ("bytes", purge.bytes.into()),
            ("next", purge.next.into()),
            ("stale_days", purge.stale_days.into()),
            ("deferred", purge.deferred.into()),
            ("listed", purge.listed.into()),
            ("enforced", purge.enforced.into()),
        ]);
        let again = purge.is_due_again(call.at(1).as_float(), call.float(2));
        let more = [
            fields,
            purge.key(person).into(),
            purge.message().into(),
            again.into(),
        ];
        with(texts([&person.0, &person.1]), more)
    });
    Ok(Json::List(each.collect()))
}

fn removed(call: &Call<'_>) -> Answer {
    let found = Removed::collect(&call.prometheus(0)).map_err(|why| why.0)?;
    let parts = call.at(1).items();
    let each = found.iter().map(|(person, removed)| {
        let fields = object([
            ("files", removed.files.into()),
            ("bytes", removed.bytes.into()),
            ("at", removed.at.into()),
        ]);
        let parts = parts.iter().map(|part| {
            let bytes = part.get("bytes").as_float().unwrap_or_default();
            (part.get("part").text(), bytes)
        });
        let more = [
            fields,
            removed.key(person).into(),
            removed.message(parts).into(),
        ];
        with(texts([&person.0, &person.1]), more)
    });
    Ok(Json::List(each.collect()))
}

fn told(call: &Call<'_>) -> Json {
    let record = call.at(0).as_map().into_iter().flatten();
    let record = record
        .map(|(key, at)| (key.to_owned(), at.clone()))
        .collect();
    let missed: Vec<String> = call
        .at(1)
        .items()
        .iter()
        .map(|key| key.text().to_owned())
        .collect();
    let at = purge_told_at(&record);
    let at = at
        .iter()
        .map(|((host, user), at)| with(texts([host, user]), [(*at).into()]));
    Json::List(vec![
        Json::List(at.collect()),
        purge_told_metrics(&record, &missed).into(),
    ])
}

fn words(call: &Call<'_>) -> Json {
    let language = call.language(4);
    let entry = Entry {
        from: call.float(1),
        ..Entry::default()
    };
    Json::List(vec![
        consequences(call.at(0).truthy(), language).into(),
        starts_text(&entry, language).into(),
        change(call.float(2), call.at(3).as_float()).into(),
    ])
}

pub(super) fn answer(name: &str, call: &Call<'_>) -> Option<Answer> {
    Some(match name {
        "disk" => report(call),
        "disk_card" => card(call),
        "purge" => purge(call),
        "removed" => removed(call),
        "told" => Ok(told(call)),
        "disk_words" => Ok(words(call)),
        _ => return None,
    })
}
