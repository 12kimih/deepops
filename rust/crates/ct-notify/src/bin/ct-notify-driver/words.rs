//! The functions that ask nothing of Slack: the Markdown, and what a message is written with.

use ct_notify::rich::{self, Content};
use ct_notify::slack::{self, Logged, Message, text, wire};
use ct_text::Json;
use ct_text::i18n::Language;
use ct_text::json::object;

use crate::call::{Call, content, list, listed, pair, rows, size, written};

pub(crate) fn rich_answer(name: &str, call: &Call<'_>) -> Option<Json> {
    let given = |i: usize| listed(call.at(i));
    Some(match name {
        "blocks" | "sections" => list(rich::blocks(call.text(0))),
        "plain" => rich::plain(call.text(0)).into(),
        "mrkdwn" => {
            let shown = rich::mrkdwn(call.text(0));
            list(vec![
                shown.text.clone().into(),
                shown.text.into(),
                shown.lost.into(),
            ])
        }
        "message" => {
            let content = Content::new(call.text(0), given(1));
            object([
                ("text", content.text.into()),
                ("blocks", list(content.blocks)),
            ])
        }
        "dividers" => list(rich::dividers(call.items(0))),
        "header" => rich::header(call.text(0)),
        "context" => rich::context(&call.texts(0)),
        "fields" => rich::fields(&call.texts(0)),
        "section" => rich::section(call.text(0), Some(call.at(1)).filter(|b| b.truthy())),
        "quiet" => list(rich::quiet(call.items(0))),
        "quiet_text" => rich::quiet_text(call.text(0)).into(),
        "quiet_attachments" => list(rich::quiet_attachments(call.items(0))),
        "markdown" => rich::markdown(call.at(0)).into(),
        "read" => rich::read(call.items(0)).into(),
        "problems" => rich::problems(call.at(0), call.text(1)).into(),
        "problems_of_pair" => rich::message_problems(call.text(0), call.at(1), "message").into(),
        _ => return None,
    })
}

pub(crate) fn text_answer(name: &str, call: &Call<'_>) -> Option<Json> {
    let message = || Message(call.at(0).clone());
    Some(match name {
        "escape" if call.on(1) => text::escape_code(call.text(0)).into(),
        "escape" => text::escape(call.text(0)).into(),
        "bar" => text::bar(call.time(0), call.size(1)).into(),
        "table" => {
            let right: Vec<usize> = call.items(2).iter().map(size).collect();
            text::table(&call.texts(0), &rows(call.at(1)), &right).into()
        }
        "mentioning" => {
            let (text, blocks) = slack::mentioning(call.text(0), call.text(1), call.items(2));
            // Without blocks the Python gives back what it was given: none, or an empty list.
            let blocks = if call.on(2) {
                list(blocks)
            } else {
                call.at(2).clone()
            };
            list(vec![text.into(), blocks])
        }
        "mentioning_closing" => list(slack::mentioning_closing(call.text(0), call.items(1))),
        "unmentioning" => {
            let (who, rest) = slack::unmentioning(call.text(0));
            list(vec![who.into(), rest.into()])
        }
        "said" => {
            let (text, shown) = slack::said(call.text(0), call.items(1));
            list(vec![text.into(), shown.into()])
        }
        "shows_alike" => slack::shows_alike(call.items(0), call.items(1)).into(),
        "pages" => {
            let pages = text::pages(call.text(0), call.items(1)).into_iter();
            list(pages.map(|page| pair(page.text, page.blocks)).collect())
        }
        "mentions" => {
            let found = slack::mentions(&content(call.at(0)));
            list(vec![found.person().into(), found.group().into()])
        }
        "copies" => {
            let messages: Vec<Message> = call.items(1).iter().cloned().map(Message).collect();
            let messages: Vec<&Message> = messages.iter().collect();
            written(slack::copies(call.text(0), &messages))
        }
        "dm_log_entry" => {
            let logged = if call.on(4) {
                Logged::Sent(call.text(3))
            } else {
                Logged::NotSent
            };
            written(slack::dm_log_entry(
                call.text(0),
                call.text(1),
                &content(call.at(2)),
                logged,
            ))
        }
        "reaches_person" => {
            let given = call.map(1);
            let params: Vec<(&str, &str)> = given
                .iter()
                .map(|(name, value)| (name, value.text()))
                .collect();
            wire::reaches_person(call.text(0), &params, &slack::Mentions::default()).into()
        }
        "marked" => {
            let part = call.at(1).as_int().unwrap_or(0);
            slack::marked(call.text(0), part, &call.map(2))
        }
        "kept_about" => Json::Map(message().about()),
        "key_of" => message().key().map(str::to_owned).into(),
        "recorded" => message().recorded().map(str::to_owned).into(),
        "is_page" => message().is_page().into(),
        "fold_text" => {
            let language = if call.text(0) == "ko" {
                Language::Korean
            } else {
                Language::English
            };
            slack::fold_text(language, call.at(1).as_int().unwrap_or(0)).into()
        }
        _ => return None,
    })
}
