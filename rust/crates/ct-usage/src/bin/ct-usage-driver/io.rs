//! The calls of the I/O report and of the alerts that name a person.

use std::collections::BTreeSet;

use ct_site::Site;
use ct_text::Json;
use ct_text::i18n::Language;
use ct_text::json::object;
use ct_usage::io_report::{
    Cancelled, JobTime, Judged, Person, Report, Source, Targets, What, login_load, over_words,
    percent, quoted, slow_words,
};
use ct_usage::person_alerts::{Kind, collect, rule_of};

use super::{Answer, Call};

fn list<T>(items: impl IntoIterator<Item = T>, each: impl Fn(T) -> Json) -> Json {
    Json::List(items.into_iter().map(each).collect())
}

fn times(times: &[JobTime]) -> Json {
    list(times, |time| {
        let (host, job) = (time.host.as_str(), time.job.as_str());
        Json::List(vec![host.into(), job.into(), time.seconds.into()])
    })
}

fn by_host(times: &[(String, f64)]) -> Json {
    list(times, |(host, seconds)| {
        Json::List(vec![host.as_str().into(), (*seconds).into()])
    })
}

fn person(person: &Person) -> Json {
    object([
        ("user", person.user.as_str().into()),
        ("mount", person.mount.as_str().into()),
        ("seconds", person.seconds.into()),
        ("share", person.share.into()),
        ("jobs", times(&person.jobs)),
        ("proven", times(&person.proven)),
        ("logins", by_host(&person.logins)),
        ("nodes", by_host(&person.nodes)),
        ("held", person.held.into()),
        ("slow_at", person.slow_at.into()),
        ("measure", person.measure.as_str().into()),
        ("now", person.now.into()),
        ("key", person.key().into()),
    ])
}

fn report(call: &Call<'_>) -> Answer {
    let mounts: Vec<String> = call
        .at(1)
        .items()
        .iter()
        .map(|mount| mount.text().to_owned())
        .collect();
    let (minutes, window, user) = (call.whole(2), call.whole(3), call.at(4).as_str());
    let report = Report::collect(
        &call.prometheus(0),
        &mounts,
        minutes,
        window,
        user,
        &Site::load(),
    );
    let report = report.map_err(|why| why.0)?;
    let mounts = report.mounts.iter().map(|(name, mount)| {
        let fields = object([
            ("total", mount.total.into()),
            ("busy", mount.busy.into()),
            ("slow", list(&mount.slow, |host| host.as_str().into())),
            ("slow_at", mount.slow_at.into()),
        ]);
        (name.clone(), fields)
    });
    let heavy = report.heavy(call.float(5));
    let saturated = report.saturated(call.float(6), &heavy);
    Ok(object([
        ("minutes", report.minutes.into()),
        ("window", report.window.into()),
        ("mounts", Json::Map(mounts.collect())),
        ("people", list(&report.people, person)),
        ("proven_known", report.proven_known.into()),
        ("heavy", list(&heavy, |person| person.key().into())),
        (
            "saturated",
            list(saturated, |(mount, busy)| {
                Json::List(vec![mount.into(), busy.into()])
            }),
        ),
    ]))
}

fn read(given: &Json) -> Person {
    let text = |of: &Json, at: usize| of.items().get(at).map_or("", Json::text).to_owned();
    let float = |of: &Json, at: usize| of.items().get(at).and_then(Json::as_float).unwrap_or(0.0);
    let times = |name: &str| -> Vec<JobTime> {
        let rows = given.get(name).items().iter();
        rows.map(|row| JobTime {
            host: text(row, 0),
            job: text(row, 1),
            seconds: float(row, 2),
        })
        .collect()
    };
    let hosts = |name: &str| -> Vec<(String, f64)> {
        let rows = given.get(name).items().iter();
        rows.map(|row| (text(row, 0), float(row, 1))).collect()
    };
    Person {
        user: given.get("user").text().to_owned(),
        mount: given.get("mount").text().to_owned(),
        seconds: given.get("seconds").as_float().unwrap_or(0.0),
        share: given.get("share").as_float().unwrap_or(0.0),
        jobs: times("jobs"),
        proven: times("proven"),
        logins: hosts("logins"),
        nodes: hosts("nodes"),
        slow_at: given.get("slow_at").as_float(),
        measure: given.get("measure").text().to_owned(),
        ..Person::default()
    }
}

fn source(source: &Source) -> Json {
    Json::List(vec![
        source.id().into(),
        source.line().into(),
        source.share.into(),
        source.proven.into(),
        match source.what {
            What::Login { take } => take.into(),
            _ => Json::Null,
        },
    ])
}

/// What a person's logins on a node do on a mount.
fn load(call: &Call<'_>) -> Answer {
    let load = login_load(&call.prometheus(0), &read(call.at(1)), call.text(2));
    load.map(Json::from).map_err(|why| why.0)
}

/// What a cancel would take of a person, and what they are told of it.
fn cancel(call: &Call<'_>) -> Json {
    let set = |at: usize| -> BTreeSet<String> {
        let items = call.at(at).items().iter();
        items.map(|item| item.text().to_owned()).collect()
    };
    let person = read(call.at(0));
    let (share, gone, logins) = (call.float(1), set(2), set(3));
    let site = Site::load();
    let targets = Targets::of(&person, share, &gone, &logins, &site);
    let slow: Vec<String> = call
        .at(4)
        .items()
        .iter()
        .map(|host| host.text().to_owned())
        .collect();
    // What a login's node answers it ended, in the message of a cancel that took it.
    let took: Vec<Source> = targets
        .take
        .iter()
        .map(|source| match source.what {
            What::Login { .. } => source.ended(7, "rsync", 0.5),
            _ => source.clone(),
        })
        .collect();
    let cancelled = Cancelled {
        person: &person,
        jobs: &took,
        share,
        slow: &slow,
        window: 86_400,
        after: 7260,
    };
    Json::List(vec![
        list(&person.parts(&BTreeSet::new(), &site), source),
        list(&person.parts(&gone, &site), source),
        list(&targets.take, source),
        list(&targets.unproven, source),
        cancelled.message().into(),
    ])
}

fn words(call: &Call<'_>) -> Json {
    let judged = Judged {
        share: call.float(0),
        slow_nodes: call.whole(1),
    };
    let (at, language) = (call.at(2).as_float(), call.language(3));
    Json::List(vec![
        percent(judged.share).into(),
        slow_words(at, language).into(),
        over_words(judged, at, language).into(),
    ])
}

fn alerts(call: &Call<'_>) -> Answer {
    let items =
        collect(&call.prometheus(0), call.at(1).as_str(), &Site::load()).map_err(|why| why.0)?;
    Ok(list(items, |mut item| {
        let key = item.key();
        let facts =
            [Language::Korean, Language::English].map(|language| item.fact(language).into());
        let follows =
            [Language::Korean, Language::English].map(|language| item.follows(language).into());
        let (told, plain) = (item.is_told(), item.message());
        item.limit = Some("노드당 GPU 4, 8장".to_owned());
        let limited = item.message();
        "cancelled".clone_into(&mut item.outcome);
        Json::List(vec![
            item.kind.id().into(),
            item.user.as_str().into(),
            item.host.as_str().into(),
            Json::List(facts.to_vec()),
            Json::List(follows.to_vec()),
            rule_of(&key).into(),
            key.as_str().into(),
            told.into(),
            plain.into(),
            limited.into(),
            item.message().into(),
            item.key().into(),
            item.is_told().into(),
        ])
    }))
}

fn limits(call: &Call<'_>) -> Answer {
    let prometheus = call.at(0).as_str().map(|_| call.prometheus(0));
    let language = call.language(1);
    let mut found = Vec::new();
    for kind in Kind::ALL {
        let limit = kind
            .limit(prometheus.as_ref(), language)
            .map_err(|why| why.0)?;
        found.push(Json::List(vec![
            kind.id().into(),
            kind.forbids().into(),
            limit.into(),
        ]));
    }
    Ok(Json::List(found))
}

pub(super) fn answer(name: &str, call: &Call<'_>) -> Option<Answer> {
    Some(match name {
        "io" => report(call),
        "cancel" => Ok(cancel(call)),
        "login_load" => load(call),
        "io_words" => Ok(words(call)),
        "quoted" => Ok(quoted(call.text(0)).into()),
        "judged" => Judged::read(&call.prometheus(0))
            .map_err(|why| why.0)
            .map(|judged| {
                judged.map_or(Json::Null, |judged| {
                    Json::List(vec![judged.share.into(), judged.slow_nodes.into()])
                })
            }),
        "alerts" => alerts(call),
        "limits" => limits(call),
        _ => return None,
    })
}
