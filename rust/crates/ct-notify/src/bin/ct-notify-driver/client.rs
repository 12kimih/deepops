//! The client of Slack, and what it is asked to do.

use std::path::PathBuf;
use std::time::Duration;

use ct_notify::cards::DayLog;
use ct_notify::slack::{
    self, Class, Counts, DailyLog, Dm, Error, Keep, Log, Message, Page, PinKind, Post, Record,
    Revision, Setup, Slack, Tells, Under,
};
use ct_text::Json;
use ct_text::i18n::Language;

use crate::call::{Answer, Call, Held, No, events, ledger, list, listed, pages, replies, said};

pub(crate) fn client(options: &Json) -> Slack {
    let log = options.get("log").as_str();
    let counts = options.get("counts").items();
    let seconds = |key: &str| options.get(key).as_float().map(Duration::from_secs_f64);
    let mut setup = Setup {
        dry_run: options.get("dry_run").truthy(),
        log: log.map(DailyLog::of_notices),
        budget: seconds("budget"),
        ..Setup::default()
    };
    if let [path, sender] = counts {
        setup.counts = Some(Counts::new(PathBuf::from(path.text()), sender.text()));
    }
    if options.find("ledger").is_some() {
        setup.ledger = Some(ledger(options.get("ledger")));
    }
    let places = options.get("places").as_map().into_iter().flatten();
    setup.places = places
        .map(|(name, role)| (name.to_owned(), said(role)))
        .collect();
    setup.admins = said(options.get("admins"));
    if let Some(timeout) = seconds("timeout") {
        setup.timeout = timeout;
    }
    // Left alone where the call leaves it out: what a client does by default is judged too.
    if let Some(tells) = options.find("tells") {
        setup.tells = if tells.truthy() {
            Tells::People
        } else {
            Tells::Nobody
        };
    }
    Slack::new(
        options.find("token").map_or("xoxb-judge", Json::text),
        setup,
    )
}

fn class<'a>(name: Option<&str>, key: &'a str) -> Option<Class<'a>> {
    Some(match name? {
        "kept" => Class::Kept,
        "notice" => Class::Notice,
        "log" => Class::Log,
        "report" => Class::Report,
        "event" => Class::Event,
        "action" => Class::Action(key),
        "answer" => Class::Answer,
        "restored" => Class::Restored,
        _ => return None,
    })
}

fn messages(found: Vec<Message>) -> Json {
    list(found.into_iter().map(|message| message.0).collect())
}

pub(crate) fn sends(
    name: &str,
    call: &Call<'_>,
    held: &mut Held,
    slack: &mut Slack,
) -> Option<Answer> {
    let sent = |sent: slack::Sent| list(vec![sent.channel.into(), sent.ts.into()]);
    let metadata = |i: usize| Some(call.at(i).clone()).filter(Json::truthy);
    let done = match name {
        "call" => {
            let params = call.map(1);
            let params: Vec<(String, String)> = params
                .iter()
                .map(|(name, value)| (name.to_owned(), said(value)))
                .collect();
            let params: Vec<(&str, &str)> = params
                .iter()
                .map(|(name, value)| (name.as_str(), value.as_str()))
                .collect();
            slack.call(call.text(0), &params)
        }
        "granted_scopes" => slack
            .granted_scopes()
            .map(|scopes| scopes.into_iter().collect::<Vec<_>>().into()),
        "post" => slack
            .post(&Post {
                channel: call.text(0),
                text: call.text(1),
                blocks: call.items(2),
                thread_ts: call.named(3),
                metadata: metadata(4),
                class: class(call.named(5), call.text(6)),
                attachments: call.items(7),
            })
            .map(Json::from),
        "dm" => slack
            .dm(&Dm {
                member: call.text(0),
                text: call.text(1),
                blocks: call.items(2),
                kind: call.text(3),
                login: call.text(4),
                log: if call.on(5) { Log::Kept } else { Log::Not },
                thread_ts: call.named(6),
                events: &events(call.at(7)),
            })
            .map(sent),
        "record" => slack
            .record(call.text(0), call.text(1), call.text(2), call.items(3))
            .map(sent),
        "dm_channel" => slack.dm_channel(call.text(0)).map(Json::from),
        "update_look" => slack.update_look(
            call.text(0),
            &Message(call.at(1).clone()),
            call.text(2),
            call.items(3),
            metadata(4).as_ref(),
            listed(call.at(5)),
        ),
        "update" => slack.update(
            call.text(0),
            call.text(1),
            call.text(2),
            call.items(3),
            metadata(4).as_ref(),
            listed(call.at(5)),
        ),
        "member" => slack
            .member(call.text(0), &call.map(1), call.text(2), &mut held.cache)
            .map(|id| list(vec![id.into(), Json::Map(held.cache.clone())])),
        "daily" => {
            let log = DayLog::ALL
                .into_iter()
                .find(|log| log.key() == call.text(1));
            let mut log = DailyLog::new(call.text(0), log?, call.text(2));
            log.record(slack, &replies(call.at(3)), call.at(4).as_int())
                .map(|()| Json::Null)
        }
        "keep" => keep(call, held, slack),
        "revise" => slack
            .revise(&Revision {
                channel: call.text(0),
                ts: call.text(1),
                text: call.text(2),
                blocks: call.items(3),
                metadata: metadata(4),
                key: call.text(5),
                thread_ts: call.named(6),
                attachments: listed(call.at(7)),
            })
            .map(|()| Json::Null),
        _ => return None,
    };
    Some(done.map_err(No::from))
}

fn keep(call: &Call<'_>, held: &mut Held, slack: &mut Slack) -> Result<Json, Error> {
    let card = Page {
        text: call.text(2).to_owned(),
        blocks: call.items(3).to_vec(),
    };
    let thread = listed(call.at(4)).map(|_| pages(call.at(4)));
    let ending = call.text(6);
    let legacy = |message: &Message| message.text().ends_with(ending);
    let record = match call.at(5) {
        Json::Str(_) => held.record.clone(),
        Json::Map(_) => Some(Record::read(call.at(5))),
        _ => None,
    };
    let kept = slack.keep(&Keep {
        channel: call.text(0),
        key: call.text(1),
        card: &card,
        thread: thread.as_deref(),
        record,
        legacy: (!ending.is_empty()).then_some(&legacy),
        pin: call.on(7),
        about: call.map(8),
    })?;
    let json = kept.to_json();
    held.record = Some(kept);
    Ok(json)
}

pub(crate) fn finds(name: &str, call: &Call<'_>, slack: &mut Slack) -> Option<Answer> {
    let null = |()| Json::Null;
    let done = match name {
        "language" => slack.language(call.text(0)).map(|language| match language {
            Language::Korean => "ko".into(),
            Language::English => "en".into(),
        }),
        "ran" => {
            if let Some(counts) = slack.counts() {
                counts.ran(call.at(0).as_int());
            }
            Ok(Json::Null)
        }
        "log_failed" => {
            if let Some(counts) = slack.counts() {
                counts.add(call.text(0), slack::Outcome::LogFailed);
            }
            Ok(Json::Null)
        }
        "append" => slack
            .append(
                call.text(0),
                call.text(1),
                &replies(call.at(2)),
                call.text(3),
            )
            .map(Json::from),
        "message_at" => slack
            .message(call.text(0), call.text(1), call.named(2))
            .map(|found| found.map(|message| message.0).into()),
        "find" => slack
            .find(call.text(0), call.text(1), None, call.time(2))
            .map(Json::from),
        "lacking" => slack
            .lacking(call.text(0), call.time(1).unwrap_or(0.0))
            .map(|found| {
                let one = |lacking: slack::Lacking| {
                    list(vec![
                        lacking.key.into(),
                        lacking.lacks.into(),
                        lacking.posted.into(),
                    ])
                };
                list(found.into_iter().map(one).collect())
            }),
        "delete" if call.on(2) => {
            let under = if call.on(3) { Under::All } else { Under::Pages };
            slack
                .delete_thread(call.text(0), call.text(1), under)
                .map(null)
        }
        "delete" => slack.delete(call.text(0), call.text(1)).map(null),
        "pin_newest" => {
            let kinds = call.items(1).iter();
            let titles: Vec<Vec<String>> = kinds
                .clone()
                .map(|kind| kind.items().get(2).map(titles_of).unwrap_or_default())
                .collect();
            let kinds: Vec<PinKind<'_>> = kinds
                .zip(&titles)
                .filter_map(|(kind, titles)| match kind.items() {
                    [family, on, ..] => Some(PinKind {
                        family: family.text(),
                        is_on: on.truthy(),
                        titles,
                    }),
                    _ => None,
                })
                .collect();
            let oldest = call.time(2).unwrap_or(0.0);
            slack.pin_newest(call.text(0), &kinds, oldest).map(null)
        }
        "unpin" => slack.unpin(call.text(0), call.text(1)).map(null),
        "own_user" => slack.own().map(|own| own.user.into()),
        "channels" => slack.channels().map(list),
        "channel_id" => slack.channel_id(call.text(0)).map(Json::from),
        "history" => slack.history(call.text(0), call.time(1)).map(messages),
        "replies" => slack.replies(call.text(0), call.text(1)).map(messages),
        _ => return None,
    };
    Some(done.map_err(No::from))
}

fn titles_of(value: &Json) -> Vec<String> {
    let titles = value.items().iter();
    titles.map(|title| title.text().to_owned()).collect()
}
