//! Cards, notices, the ledger and mail.

use ct_notify::actions::Ledger;
use ct_notify::cards::{self, Column, DayLog, Fact, Report, Said, Severity};
use ct_notify::notices::{self, Kind, Mark, Medium, Memory, When};
use ct_notify::slack::{Error, Tells};
use ct_notify::{emoji, mail};
use ct_site::Site;
use ct_site::rules::{Rule, by_id};
use ct_sys::exits::Failure;
use ct_sys::time;
use ct_text::Json;
use ct_text::number::truncate;

use crate::call::{Answer, Call, Held, No, events, ledger, list, pair, rows};

pub(crate) fn card_answer(name: &str, call: &Call<'_>) -> Option<Answer> {
    let report = || Report::ALL.into_iter().find(|r| r.key() == call.text(0));
    let rule = |id: &Json| -> Option<&'static Rule> { by_id(id.text()) };
    Some(Ok(match name {
        "mark" => emoji::mark(call.text(0)).into(),
        "title" => return Some(cards::title(call.text(0), call.text(1)).map_err(No::from)),
        "announcement" => cards::announcement(call.text(0)),
        "status" => cards::status(report()?, call.text(1)),
        "status_titles" => report()?.titles().into(),
        "titled" => cards::titled(call.text(0), call.text(1)).into(),
        "day_log" => {
            let log = DayLog::ALL
                .into_iter()
                .find(|log| log.key() == call.text(0))?;
            let (text, blocks) = cards::day_log(log, call.text(1), call.size(2), call.items(3));
            pair(text, blocks)
        }
        "by_person" => list(cards::by_person(&events(call.at(0)))),
        "counted" => cards::counted(call.size(0), call.text(1), call.text(2)).into(),
        "part" => {
            let part = cards::part(call.text(0), &call.texts(1));
            return Some(part.map(list).map_err(No::from));
        }
        "sub" => {
            let sub = cards::sub(call.text(0), call.text(1));
            return Some(sub.map(Json::from).map_err(No::from));
        }
        "facts" => {
            let given = rows(call.at(0));
            let fact = |row: &Vec<String>| match row.as_slice() {
                [label, value, state] => Some([label.clone(), value.clone(), state.clone()]),
                _ => None,
            };
            let given: Vec<[String; 3]> = given.iter().filter_map(fact).collect();
            let facts: Vec<Fact<'_>> = given
                .iter()
                .map(|[label, value, state]| Fact {
                    label,
                    value,
                    state,
                })
                .collect();
            return Some(cards::facts(&facts).map_err(No::from));
        }
        "grid" => {
            let names = call.texts(0);
            let columns: Vec<Column<'_>> = names
                .iter()
                .map(|name| match name.strip_prefix('=') {
                    Some(own) => Column::Named(own),
                    None => Column::Of(name),
                })
                .collect();
            cards::grid(&columns, &rows(call.at(1))).into()
        }
        "top" => cards::top(&Site::load()).into(),
        "note" => cards::note(call.text(0)),
        "said_call" => {
            let severity = Severity::ALL
                .into_iter()
                .find(|own| own.key() == call.text(0))?;
            let [when, effect, now, todo] = [2, 3, 4, 5].map(|at| call.text(at));
            let said = Said {
                when,
                effect,
                now,
                todo,
            };
            let (text, blocks) = cards::call(severity, call.text(1), &said);
            pair(text, blocks)
        }
        "missing" => list(cards::missing(&call.texts(0))),
        "dashboard" => list(cards::dashboard(call.text(0))),
        "pinned_reports" => {
            let keys = cards::PINNED_REPORTS.map(|report| Json::from(report.key()));
            list(keys.to_vec())
        }
        "days" => {
            let at = |i| time::local(truncate(call.time(i).unwrap_or(0.0)));
            time::days(at(0), at(1)).into()
        }
        "notice" => {
            let (text, blocks) = cards::notice(rule(call.at(0))?, call.text(1));
            pair(text, blocks)
        }
        "notices" => {
            let parts = call.items(0).iter().filter_map(|part| match part.items() {
                [id, text] => Some((rule(id)?, text.text())),
                _ => None,
            });
            let (text, blocks) = cards::notices(&parts.collect::<Vec<_>>());
            pair(text, blocks)
        }
        _ => return None,
    }))
}

pub(crate) fn notice_answer(name: &str, call: &Call<'_>, held: &mut Held) -> Option<Answer> {
    let medium = || Medium::read(call.at(0), call.text(1));
    let done: Result<Json, Failure> = match name {
        "medium" => return Some(medium().map(|m| m.to_string().into()).map_err(No::from)),
        "tells" => {
            return Some(
                medium()
                    .map(|m| (m.tells() == Tells::People).into())
                    .map_err(No::from),
            );
        }
        "made" => {
            let made = Medium::read(call.at(0), "").map(|m| m.makes(call.on(1)).into());
            return Some(made.map_err(No::from));
        }
        "kind" => Ok(match notices::kind(call.text(0)) {
            Some(Kind::Action) => "action".into(),
            Some(Kind::State) => "state".into(),
            Some(Kind::Event) => "event".into(),
            None => Json::Null,
        }),
        "due" => {
            let (current, mut told) = (call.texts(0), call.map(1));
            let current: Vec<&str> = current.iter().map(String::as_str).collect();
            let memory = Memory {
                clear: call.time(3),
                seen: call.on(4),
            };
            let due = notices::due(&current, &mut told, call.at(2), memory);
            let due = due.into_iter().map(Json::from).collect();
            Ok(list(vec![list(due), Json::Map(told)]))
        }
        "attempt" => Ok(attempt(call, held)),
        "told_at" => {
            let told = call.map(0);
            // The time as it stands there, an integer or not.
            let at = notices::told_at(&told, call.text(1));
            Ok(at.and_then(|_| told.get(call.text(1)).cloned()).into())
        }
        "ledger_add" => {
            let now = call.time(3).unwrap_or(0.0);
            let added = ledger(call.at(0)).add(call.text(1), &events(call.at(2)), now);
            added.map(|()| Json::Null)
        }
        "ledger_publish" => {
            let now = call.time(1).unwrap_or(0.0);
            ledger(call.at(0)).publish(now).map(|()| Json::Null)
        }
        "ledger_of" => Ok(Ledger::of(&call.map(0))
            .map(|ledger| {
                list(vec![
                    ledger.path.display().to_string().into(),
                    ledger.textfile.display().to_string().into(),
                    ledger.window.into(),
                ])
            })
            .into()),
        _ => return None,
    };
    Some(done.map_err(No::from))
}

/// Base64 undone, for a file the judge gives so.
fn based(text: &str) -> Vec<u8> {
    const DIGITS: &str = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let digits: Vec<u32> = text
        .chars()
        .filter_map(|c| u32::try_from(DIGITS.find(c)?).ok())
        .collect();
    let bytes = digits.chunks(4).flat_map(|chunk| {
        let whole =
            chunk.iter().fold(0, |whole, digit| whole << 6 | digit) << (6 * (4 - chunk.len()));
        let [_, bytes @ ..] = whole.to_be_bytes();
        bytes.into_iter().take(chunk.len() - 1).collect::<Vec<u8>>()
    });
    bytes.collect()
}

fn a_mail(call: &Call<'_>, from: usize) -> mail::Mail {
    let file = |file: &Json| {
        let part = |i: usize| file.items().get(i).map(Json::text).unwrap_or_default();
        mail::Attachment {
            name: part(0).to_owned(),
            kind: format!("{}/{}", part(1), part(2)),
            data: based(part(3)),
        }
    };
    mail::Mail {
        subject: call.text(from).to_owned(),
        sender: call.text(from + 1).to_owned(),
        recipients: call.texts(from + 2),
        text: call.text(from + 3).to_owned(),
        page: call.text(from + 4).to_owned(),
        attachments: call.items(from + 5).iter().map(file).collect(),
        message_id: call.text(from + 6).to_owned(),
    }
}

pub(crate) fn mail_answer(name: &str, call: &Call<'_>) -> Option<Answer> {
    let failed = |error: &dyn std::fmt::Display| No::Said(error.to_string());
    let smtp = |place: &str| mail::Smtp::read(call.at(0), place).map_err(No::from);
    Some(match name {
        "mail_check" => smtp(call.text(1)).map(|_| Json::Null),
        "mail_sender" => {
            let named = call.at(0).get("sender").text().to_owned();
            let server = mail::Smtp::read(call.at(0).get("smtp"), "x").map_err(No::from);
            server.map(|server| server.sender(&named).into())
        }
        "mail_build" => a_mail(call, 0)
            .to_bytes()
            .map(|bytes| bytes.into_iter().map(char::from).collect::<String>().into())
            .map_err(|error| failed(&error)),
        "mail_send" => smtp("x").and_then(|smtp| {
            let refused = mail::send(&smtp, &a_mail(call, 1)).map_err(|error| failed(&error))?;
            let one = |refusal: &mail::Refusal| {
                let said = refusal.reply.said().iter().map(|&b| char::from(b));
                let reply = [
                    i64::from(refusal.reply.code()).into(),
                    said.collect::<String>().into(),
                ];
                (refusal.address.clone(), list(reply.into()))
            };
            let each = Json::Map(refused.iter().map(one).collect());
            let said = match refused.as_slice() {
                [] => String::new(),
                _ => mail::Refused(refused).to_string(),
            };
            Ok(list(vec![each, said.into()]))
        }),
        _ => return None,
    })
}

fn attempt(call: &Call<'_>, held: &mut Held) -> Json {
    let mut send = || match call.at(2).items() {
        [said, code] => Err(Error::Refused {
            said: said.text().to_owned(),
            code: code.as_str().map(str::to_owned),
        }),
        _ => Ok(()),
    };
    let when = if call.on(4) {
        When::Delivered
    } else {
        When::Tried
    };
    let mut marks = [Mark {
        key: call.text(0),
        times: &mut held.told,
        missed: &mut held.missed,
    }];
    let error = notices::attempt(
        &mut marks,
        call.at(1),
        call.on(3).then_some(&mut send),
        when,
    );
    list(vec![
        error.map(|error| error.to_string()).into(),
        Json::Map(held.told.clone()),
        Json::Map(held.missed.clone()),
    ])
}
