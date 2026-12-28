//! Who holds an increase and who waits, and what a round makes of it.

use std::collections::BTreeMap;

use ct_text::json::{Map, object};
use ct_text::text::{strip, words};
use ct_text::{Json, number};

use super::Rule;
use crate::amount::total;
use crate::fault::Error;

const DAY: i64 = 86400;
const YEAR: i64 = 365 * DAY;

/// Why an increase ends.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Why {
    /// It ran its longest.
    Max,
    /// Somebody waits for its place.
    Handover,
    /// The file system is full.
    Full,
    /// Its person gave it back.
    Returned,
    /// Its person has no limit here any more.
    Left,
}

impl Why {
    fn word(self) -> &'static str {
        match self {
            Why::Max => "max",
            Why::Handover => "handover",
            Why::Full => "full",
            Why::Returned => "returned",
            Why::Left => "left",
        }
    }
}

/// What a person must be told.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Happened {
    Started,
    Ending,
    Ended,
    Waiting,
}

impl Happened {
    fn word(self) -> &'static str {
        match self {
            Happened::Started => "started",
            Happened::Ending => "ending",
            Happened::Ended => "ended",
            Happened::Waiting => "waiting",
        }
    }
}

/// An increase or a request for one. A time of 0 is none yet.
#[derive(Debug, Clone, PartialEq, Eq)]
struct Record {
    user: String,
    /// The bytes it adds to its person's own limit, known once it starts.
    amount: i64,
    reason: String,
    asked: i64,
    started: i64,
    ends: i64,
    /// Why it ends, "" while nobody knows.
    why: String,
    ended: i64,
    /// When its person was told that it waits; None before.
    told: Option<i64>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
struct Event {
    id: i64,
    kind: String,
    at: i64,
    record: Record,
}

/// Who holds an increase, who waits, and what they have not been told yet.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Document {
    increases: Vec<Record>,
    events: Vec<Event>,
    seq: i64,
    /// When the round last asked for increases back because the file system was full.
    reclaimed: i64,
}

/// What the file system has now.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Disk {
    pub size: i64,
    pub used: i64,
    /// The bytes each person uses.
    pub people: BTreeMap<String, i64>,
    /// Each person's own limit in bytes.
    pub limits: BTreeMap<String, i64>,
}

/// What an increase adds to its person's limit.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Held {
    pub bytes: i64,
    /// 0 while its end is not told yet.
    pub ends: i64,
}

fn whole(from: &Json, key: &str) -> Result<i64, Error> {
    from.get(key).as_int().ok_or_else(|| damaged(from, key))
}

fn word(from: &Json, key: &str) -> Result<String, Error> {
    let text = from.get(key).as_str().ok_or_else(|| damaged(from, key))?;
    Ok(text.to_owned())
}

fn damaged(from: &Json, key: &str) -> Error {
    let shown: String = from.repr().chars().take(80).collect();
    Error::Broken(format!("the increases' document has no {key} in {shown}"))
}

/// The keys of a record the bot is shown and an event has, in their order.
fn shared(record: &Record) -> [(&'static str, Json); 7] {
    [
        ("user", record.user.as_str().into()),
        ("amount", record.amount.into()),
        ("reason", record.reason.as_str().into()),
        ("asked", record.asked.into()),
        ("started", record.started.into()),
        ("ends", record.ends.into()),
        ("why", record.why.as_str().into()),
    ]
}

impl Record {
    fn read(from: &Json, ended: i64) -> Result<Self, Error> {
        Ok(Record {
            user: word(from, "user")?,
            amount: whole(from, "amount")?,
            reason: word(from, "reason")?,
            asked: whole(from, "asked")?,
            started: whole(from, "started")?,
            ends: whole(from, "ends")?,
            why: word(from, "why")?,
            ended,
            told: from.get("told").as_int(),
        })
    }

    fn json(&self) -> Json {
        let mut map: Map = shared(self).into_iter().collect();
        map.insert("ended", self.ended.into());
        if let Some(told) = self.told {
            map.insert("told", told.into());
        }
        Json::Map(map)
    }

    fn runs(&self) -> bool {
        self.started != 0 && self.ended == 0
    }

    fn waits(&self) -> bool {
        self.started == 0 && self.ended == 0
    }
}

impl Document {
    /// A document as its file has it, null for no file. One that is no document is an error:
    /// read as nobody's, every increase it holds would be taken back.
    pub fn read(from: &Json) -> Result<Self, Error> {
        if *from == Json::Null {
            return Ok(Document::default());
        }
        let list = |key| match from.get(key) {
            Json::List(items) => Ok(items.as_slice()),
            _ => Err(damaged(from, key)),
        };
        let increases = list("increases")?.iter();
        let events = list("events")?.iter().map(|event| {
            Ok(Event {
                id: whole(event, "id")?,
                kind: word(event, "kind")?,
                at: whole(event, "at")?,
                record: Record::read(event, 0)?,
            })
        });
        Ok(Document {
            increases: increases
                .map(|record| Record::read(record, whole(record, "ended")?))
                .collect::<Result<_, Error>>()?,
            events: events.collect::<Result<_, Error>>()?,
            seq: whole(from, "seq")?,
            reclaimed: whole(from, "reclaimed")?,
        })
    }

    /// Puts the document into the file's object, any other key of it kept.
    pub(super) fn write(&self, into: &mut Map) {
        let events = self.events.iter().map(|event| {
            let head = [
                ("id", event.id.into()),
                ("kind", event.kind.as_str().into()),
                ("at", event.at.into()),
            ];
            Json::Map(head.into_iter().chain(shared(&event.record)).collect())
        });
        let increases = self.increases.iter().map(Record::json);
        into.insert("increases", Json::List(increases.collect()));
        into.insert("events", Json::List(events.collect()));
        into.insert("seq", self.seq.into());
        into.insert("reclaimed", self.reclaimed.into());
    }

    fn running(&self) -> impl Iterator<Item = &Record> {
        self.increases.iter().filter(|record| record.runs())
    }

    /// The places of the records a test holds for.
    fn places(&self, test: impl Fn(&Record) -> bool) -> Vec<usize> {
        let numbered = self.increases.iter().enumerate();
        numbered
            .filter(|(_, record)| test(record))
            .map(|(place, _)| place)
            .collect()
    }

    /// How many days of the last year a person held an increase.
    fn days_held(&self, user: &str, now: f64) -> f64 {
        let held = |record: &Record| {
            let ended = if record.ended == 0 {
                now
            } else {
                number::float(record.ended)
            };
            let started = number::float(record.started).max(now - number::float(YEAR));
            (ended.min(now) - started).max(0.0)
        };
        let own = self
            .increases
            .iter()
            .filter(|record| record.user == user && record.started != 0);
        own.map(held).sum::<f64>() / number::float(DAY)
    }

    /// The waiting requests, the first to start first.
    fn waiting(&self, now: f64) -> Vec<usize> {
        let mut found = self.places(Record::waits);
        let key = |&place: &usize| {
            let record = self.increases.get(place);
            record.map(|r| (self.days_held(&r.user, now), r.asked, r.user.as_str()))
        };
        found.sort_by(|a, b| {
            key(a)
                .partial_cmp(&key(b))
                .unwrap_or(std::cmp::Ordering::Equal)
        });
        found
    }

    /// The running increases past their guaranteed days that nobody told an end, the lowest in
    /// priority first.
    fn givers(&self, now: f64, rule: &Rule) -> Vec<usize> {
        let guaranteed = number::float(rule.guaranteed_days * DAY);
        let mut found = self.places(|record| {
            record.runs() && record.ends == 0 && now - number::float(record.started) >= guaranteed
        });
        let key = |&place: &usize| {
            let record = self.increases.get(place);
            record.map(|r| (-self.days_held(&r.user, now), r.started, r.user.as_str()))
        };
        found.sort_by(|a, b| {
            key(a)
                .partial_cmp(&key(b))
                .unwrap_or(std::cmp::Ordering::Equal)
        });
        found
    }

    /// What the quota tool adds to each limit now.
    pub fn held(&self, now: f64) -> BTreeMap<String, Held> {
        self.running()
            .filter(|record| record.ends == 0 || now < number::float(record.ends))
            .map(|record| {
                let held = Held {
                    bytes: record.amount,
                    ends: record.ends,
                };
                (record.user.clone(), held)
            })
            .collect()
    }

    fn event(&mut self, kind: Happened, place: usize, now: i64) {
        if let Some(record) = self.increases.get(place) {
            self.seq += 1;
            self.events.push(Event {
                id: self.seq,
                kind: kind.word().to_owned(),
                at: now,
                record: record.clone(),
            });
        }
    }

    fn tell_end(&mut self, place: usize, why: Why, now: i64, rule: &Rule) {
        if let Some(record) = self.increases.get_mut(place) {
            record.ends = now + rule.notice_days * DAY;
            why.word().clone_into(&mut record.why);
        }
        self.event(Happened::Ending, place, now);
    }

    /// A person's request, waiting from now; the round that follows starts it where it may.
    pub(super) fn ask(
        &mut self,
        user: &str,
        reason: &str,
        now: i64,
        disk: &Disk,
    ) -> Result<(), Error> {
        if disk.own_limit(user) == 0 {
            // A share of none is none.
            return Err(Error::Refused("no limit".to_owned()));
        }
        let own = |record: &&Record| record.user == user && record.ended == 0;
        if self.increases.iter().find(own).is_some() {
            return Err(Error::Refused("one already".to_owned()));
        }
        if strip(reason).is_empty() {
            return Err(Error::Refused("no reason".to_owned()));
        }
        self.increases.push(Record {
            user: user.to_owned(),
            amount: 0,
            reason: words(reason).join(" "),
            asked: now,
            started: 0,
            ends: 0,
            why: String::new(),
            ended: 0,
            told: None,
        });
        Ok(())
    }

    /// A person ends their own increase now, or withdraws their request.
    pub(super) fn give_back(&mut self, user: &str, now: i64) -> Result<(), Error> {
        let own = self.places(|record| record.user == user && record.ended == 0);
        let first = own.first().copied();
        let Some(place) = first else {
            return Err(Error::Refused("none".to_owned()));
        };
        self.end_now(place, Why::Returned, now);
        Ok(())
    }

    /// Lets go of the events the bot has told.
    pub(super) fn told(&mut self, ids: &[i64]) {
        self.events.retain(|event| !ids.contains(&event.id));
    }

    /// Ends an increase at once; a request that never started is gone.
    fn end_now(&mut self, place: usize, why: Why, now: i64) {
        match self.increases.get_mut(place) {
            Some(record) if record.started != 0 => {
                (record.ends, record.ended) = (now, now);
                why.word().clone_into(&mut record.why);
            }
            Some(_) => drop(self.increases.remove(place)),
            None => {}
        }
    }

    /// One round; its new events are the document's.
    pub fn advance(&mut self, now: f64, rule: &Rule, disk: &Disk) {
        let second = number::truncate(now);
        // They left, or have no limit any more.
        let left = self.places(|record| record.ended == 0 && disk.own_limit(&record.user) == 0);
        for place in left.into_iter().rev() {
            self.end_now(place, Why::Left, second);
        }
        for place in self.places(Record::runs) {
            let over = |ends: i64| ends != 0 && number::float(ends) <= now;
            if let Some(record) = self.increases.get_mut(place)
                && over(record.ends)
            {
                record.ended = record.ends;
                self.event(Happened::Ended, place, second);
            }
        }
        let longest = (rule.max_days - rule.notice_days) * DAY;
        let at_its_last = |record: &Record| {
            record.runs()
                && record.ends == 0
                && now >= number::float(record.started) + number::float(longest)
        };
        for place in self.places(at_its_last) {
            self.tell_end(place, Why::Max, second, rule);
        }
        let room = rule.fill * number::float(disk.size);
        let used = number::float(disk.used);
        if used >= room && now - number::float(self.reclaimed) >= number::float(DAY) {
            self.reclaimed = second;
            let coming = self
                .running()
                .filter(|record| record.ends != 0)
                .map(|record| disk.over(record));
            let mut excess = used - room - number::float(total(coming));
            for place in self.givers(now, rule) {
                if excess < 0.0 {
                    break;
                }
                let over = self.increases.get(place).map_or(0, |r| disk.over(r));
                if over != 0 {
                    self.tell_end(place, Why::Full, second, rule);
                    excess -= number::float(over);
                }
            }
        }
        self.start_waiting(now, rule, disk, room);
        // No priority counts an increase that ended more than a year ago.
        self.increases.retain(|record| {
            record.ended == 0 || number::float(record.ended) > now - number::float(YEAR)
        });
    }

    fn start_waiting(&mut self, now: f64, rule: &Rule, disk: &Disk, room: f64) {
        let second = number::truncate(now);
        // Each frees one place for one who waits.
        let leaving = self.running().any(|record| record.ends != 0);
        for place in self.waiting(now) {
            let running = self.places(Record::runs);
            let fits = |document: &Self, others: &mut dyn Iterator<Item = &usize>| {
                let grow = |place: &usize| {
                    let record = document.increases.get(*place);
                    record.map_or(0, |record| disk.may_grow(record, rule))
                };
                let others = others.map(grow);
                number::float(total([disk.used, grow(&place)].into_iter().chain(others))) <= room
            };
            if running.len() < rule.places
                && fits(self, &mut running.iter())
                && number::float(disk.used) < room
            {
                if let Some(record) = self.increases.get_mut(place) {
                    record.amount = disk.adds(record, rule);
                    record.started = second;
                }
                self.event(Happened::Started, place, second);
                continue;
            }
            if let Some(record) = self.increases.get_mut(place)
                && record.told.unwrap_or(0) == 0
            {
                record.told = Some(second);
                self.event(Happened::Waiting, place, second);
            }
            if running.len() >= rule.places
                && !leaving
                && let Some(&giver) = self.givers(now, rule).first()
            {
                let ends = |place: &&usize| self.increases.get(**place).map_or(0, |r| r.ends);
                let mut staying = running
                    .iter()
                    .filter(|place| **place != giver && ends(place) == 0);
                if fits(self, &mut staying) {
                    self.tell_end(giver, Why::Handover, second, rule);
                }
            }
            return;
        }
    }

    /// What the bot shows: the rule, who holds an increase, who waits (the first to start
    /// first), and what nobody was told yet, each with the person's own limit.
    pub(super) fn listing(&self, now: f64, rule: &Rule, disk: &Disk) -> Json {
        let row = |record: &Record, more: Vec<(&'static str, Json)>| {
            let limit = disk.own_limit(&record.user);
            let limit = [("limit", limit.into())];
            let row = shared(record).into_iter().chain(more).chain(limit);
            Json::Map(row.collect())
        };
        let mut running: Vec<&Record> = self.running().collect();
        running.sort_by_key(|record| record.started);
        let waiting = self.waiting(now);
        let waiting = waiting
            .iter()
            .filter_map(|&place| self.increases.get(place));
        let events = self.events.iter().map(|event| {
            let more = vec![
                ("id", event.id.into()),
                ("kind", event.kind.as_str().into()),
                ("at", event.at.into()),
            ];
            row(&event.record, more)
        });
        let plain = |record: &Record| row(record, Vec::new());
        object([
            ("rule", rule.shown.clone()),
            (
                "running",
                Json::List(running.into_iter().map(plain).collect()),
            ),
            ("waiting", Json::List(waiting.map(plain).collect())),
            ("events", Json::List(events.collect())),
        ])
    }
}

impl Disk {
    /// A person's own limit in bytes, 0 for none.
    fn own_limit(&self, user: &str) -> i64 {
        self.limits.get(user).copied().unwrap_or(0)
    }

    /// What a person has beyond their own limit, or under it.
    fn beyond(&self, record: &Record) -> i64 {
        let used = self.people.get(&record.user).copied().unwrap_or(0);
        used - self.own_limit(&record.user)
    }

    /// What an increase adds to its person's own limit: what it was given, or would be now.
    fn adds(&self, record: &Record, rule: &Rule) -> i64 {
        if record.started == 0 {
            number::truncate(number::float(self.own_limit(&record.user)) * (rule.factor - 1.0))
        } else {
            record.amount
        }
    }

    /// What a person may still write with the increase: what they use already is counted once.
    fn may_grow(&self, record: &Record, rule: &Rule) -> i64 {
        let more = self.adds(record, rule);
        more.saturating_sub(self.beyond(record)).max(0)
    }

    /// What a person must delete once the increase has ended.
    fn over(&self, record: &Record) -> i64 {
        self.beyond(record).max(0)
    }
}
