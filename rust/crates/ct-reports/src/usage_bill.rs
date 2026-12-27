//! Each period's CPU and GPU hours of every person and group, mailed as a bill.
//!
//! A period runs from one day of a month to the day before the same day of the next; a run bills
//! the last one that has ended, once. A run of a job that crosses an edge counts the part within:
//! its elapsed time (which leaves out time suspended) in the share of its wall time inside. The
//! administrators' maintenance is in nobody's figure and has a line of its own, so that the totals
//! still add up. Billed by energy, each group's last figure is its share of what the energy
//! ledger measured, and a day the ledger lacks refuses the bill.
//!
//! No bill is mailed twice by itself. The record says "sending" before a mail goes and "sent" once
//! the server took it, each on the disk before the next step. A run that finds a period only
//! "sending" cannot know whether that mail arrived: it sends nothing and fails, every time, until
//! a person looked in a recipient's mailbox and said it, by [`settle`] or by sending it again.

mod book;
mod config;
mod hours;
mod model;
mod page;
mod period;

use std::collections::BTreeSet;
use std::fs::{self, DirBuilder, Permissions};
use std::io;
use std::os::unix::fs::{DirBuilderExt as _, PermissionsExt as _};
use std::path::{Path, PathBuf};
use std::time::Duration;

use ct_notify::mail::{Attachment, Mail, Refusal, Refused, SendError, Smtp, mailbox};
use ct_site::Site;
use ct_slurm::Slurm;
use ct_sys::digest::{Algorithm, hex};
use ct_sys::exits::Failure;
use ct_sys::files::{Held, alone, set_aside, write_atomic};
use ct_sys::{output, time};
use ct_text::Json;
use ct_text::json::{Map, Style, dumps, object, parse};
use ct_text::text;

use hours::Labs;

use crate::accounting::Maintenance;
use crate::energy_ledger::Unusable;
use crate::{days, energy_ledger, words, xlsx};

pub use book::sheets;
pub use config::{Bill, Rates};
pub use hours::{Figures, Move, Used, tally};
pub use model::{Lab, Model, Power, model};
pub use page::{body, page};
pub use period::Period;

/// What a run was asked for.
#[derive(Debug, Clone, Copy, Default)]
pub struct Asked {
    /// Write the bill and send nothing.
    pub dry_run: bool,
    /// Send a period that was sent already.
    pub force: bool,
}

/// What hands a mail to a server ([`ct_notify::mail::send`]): the recipients it refused while it
/// took the mail for the others.
pub type Post<'a> = dyn FnMut(&Smtp, &Mail) -> Result<Vec<Refusal>, SendError> + 'a;

const KEPT: Style = Style {
    indent: Some(1),
    unicode: false,
    sort_keys: true,
};
/// How long a run waits for another, which may be sending the period's mails.
const STATE_WAIT: Duration = Duration::from_secs(600);
const WORKBOOK: &str = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";

/// The record of the bills, each by its period's key with when: those whose mail was begun and not
/// seen to its end, and those the mail server took.
struct Record {
    path: PathBuf,
    sending: Map,
    sent: Map,
}

impl Record {
    /// The record; none yet where there is no file. A file that does not say is a failure: a bill
    /// that went out would be mailed again.
    fn read(path: PathBuf) -> Result<Self, Failure> {
        let text = match fs::read(&path) {
            Ok(bytes) => bytes,
            Err(error) if error.kind() == io::ErrorKind::NotFound => {
                return Ok(Record::none(path));
            }
            Err(error) => {
                let kind = words::kind(&error);
                let said = ct_sys::exits::numbered(&error);
                let name = text::repr(&path.to_string_lossy());
                return Err(Self::unread(&path, kind, &format!("{said}: {name}")));
            }
        };
        let text = match text::of_file(text) {
            Ok(text) => text,
            Err(error) => {
                return Err(Self::unread(
                    &path,
                    "UnicodeDecodeError",
                    &error.to_string(),
                ));
            }
        };
        let kept = match parse(&text) {
            Ok(kept) => kept,
            Err(error) => {
                return Err(Self::unread(&path, "JSONDecodeError", &error.to_string()));
            }
        };
        // As the Python says what it could not look into.
        let why = match &kept {
            Json::Map(_) => None,
            Json::List(_) => Some("list indices must be integers or slices, not str"),
            Json::Str(_) => Some("string indices must be integers"),
            Json::Null => Some("'NoneType' object is not subscriptable"),
            Json::Bool(_) => Some("'bool' object is not subscriptable"),
            Json::Int(_) | Json::Big(_) => Some("'int' object is not subscriptable"),
            Json::Float(_) => Some("'float' object is not subscriptable"),
        };
        if let Some(why) = why {
            return Err(Self::unread(&path, "TypeError", why));
        }
        let none = Json::Map(Map::new());
        match (kept.find("sent"), kept.find("sending").unwrap_or(&none)) {
            (Some(Json::Map(sent)), Json::Map(sending)) => Ok(Record {
                sending: sending.clone(),
                sent: sent.clone(),
                path,
            }),
            (Some(_), _) => {
                let why = "its sent or sending is no object";
                Err(Self::unread(&path, "TypeError", why))
            }
            (None, _) => Err(Self::unread(&path, "KeyError", "'sent'")),
        }
    }

    fn none(path: PathBuf) -> Self {
        Record {
            path,
            sending: Map::new(),
            sent: Map::new(),
        }
    }

    fn unread(path: &Path, kind: &str, why: &str) -> Failure {
        Failure::CannotRun(format!(
            "{} does not say which bills were sent ({kind}: {why}); nothing sent (--force sends \
             this one and begins the record anew)",
            path.display()
        ))
    }

    fn write(&self) -> Result<(), Failure> {
        let whole = object([
            ("sending", Json::Map(self.sending.clone())),
            ("sent", Json::Map(self.sent.clone())),
        ]);
        write_atomic(&self.path, &dumps(&whole, KEPT), 0o600)
    }

    /// Names the bills whose mail nobody saw to its end, none of them this run's.
    fn all_known(&self) -> Result<(), Failure> {
        if self.sending.is_empty() {
            return Ok(());
        }
        let mut open: Vec<_> = self.sending.iter().collect();
        open.sort_by_key(|&(key, _)| key);
        let said = open.iter().map(|(key, at)| unknown(key, at));
        Err(Failure::CannotRun(said.collect::<Vec<_>>().join("; ")))
    }
}

/// What is said of a bill whose mail was begun, and how a person ends it.
fn unknown(key: &str, at: &Json) -> String {
    format!(
        "the mail of {key} was being sent at {} and no run saw whether it went; look in a \
         recipient's mailbox. It arrived: slurm-usage-report --bill --settle {key}",
        moment(at)
    )
}

const IT_DID_NOT: &str = "it did not: slurm-usage-report --bill --force";

/// A time of the record as a text shows it.
fn moment(at: &Json) -> String {
    at.as_str().map_or_else(|| at.repr(), str::to_owned)
}

/// The time a record gives a bill sent now.
fn stamp(now: f64) -> Json {
    time::iso_second(time::local(ct_text::number::truncate(now))).into()
}

/// The bills' directory, made, and their record held by this run alone: two at once would both
/// find a period not sent.
fn held(bill: &Bill, who: &str) -> Result<(PathBuf, Held), Failure> {
    make_directory(&bill.directory)?;
    let path = bill.directory.join("state.json");
    let lock = alone(&path, who, STATE_WAIT)?;
    Ok((path, lock))
}

/// Notes the bill of a period, which was being sent, as sent: a person saw that it arrived.
pub fn settle(bill: &Bill, key: &str) -> Result<(), Failure> {
    let (path, _held) = held(bill, "slurm-usage-report --bill --settle")?;
    let mut record = Record::read(path)?;
    if record.sending.remove(key).is_none() {
        let mut open: Vec<&str> = record.sending.iter().map(|(key, _)| key).collect();
        open.sort_unstable();
        let open = if open.is_empty() {
            "none".to_owned()
        } else {
            open.join(", ")
        };
        return Err(Failure::CannotRun(format!(
            "no bill of {} is being sent (being sent: {open})",
            text::repr(key)
        )));
    }
    record.sent.insert(key, stamp(time::now()));
    record.write()?;
    output::write(&format!("usage bill: {key} is noted as sent\n"))
}

/// The same for the same figures of the same period of this cluster's bill, whenever and wherever
/// it is sent, so that a mail server or a reader sees that a second one is the first again; a bill
/// corrected in between is another mail.
fn message_id(bill: &Bill, model: &Model, key: &str) -> String {
    let sender = mailbox(&bill.sender);
    let what = format!(
        "{}\n{sender}\n{}",
        Site::load().get("name").text(),
        page(model, "")
    );
    let digest = hex(Algorithm::Sha256, what.as_bytes());
    let digest = digest.get(..16).unwrap_or_default();
    let domain = sender.rsplit_once('@').map_or("", |(_, domain)| domain);
    let domain = if domain.is_empty() {
        "localhost"
    } else {
        domain
    };
    format!("<usage-bill.{key}.{digest}@{domain}>")
}

/// Makes the bills' own directory, which nobody else may enter.
fn make_directory(path: &Path) -> Result<(), Failure> {
    let failed = |error| Failure::file(path, error);
    if let Some(above) = path.parent().filter(|above| !above.exists()) {
        fs::create_dir_all(above).map_err(failed)?;
    }
    match DirBuilder::new().mode(0o700).create(path) {
        Err(error) if error.kind() == io::ErrorKind::AlreadyExists && path.is_dir() => Ok(()),
        made => made.map_err(failed),
    }
}

/// Each group's energy in a period, as the ledger reports it, and each day's groups where the bill
/// has any: None where it uses none, an error with the days the ledger lacks.
fn energy(
    config: Option<&energy_ledger::config::Config>,
    exclude: &BTreeSet<String>,
    period: Period,
    has_groups: bool,
) -> Result<Option<(Power, Option<Labs>)>, Unusable> {
    let Some(config) = config else {
        return Ok(None);
    };
    let days = energy_ledger::period(config, period.first, period.last)?;
    let how = (config.pool_split, config.bill_figure.as_str());
    let power = Power::of(&energy_ledger::report::report(&days, how, exclude));
    let labs = days.into_iter().map(|(day, kept)| (day, kept.groups));
    Ok(Some((power, has_groups.then(|| labs.collect()))))
}

fn unusable(why: Unusable) -> Failure {
    let said = format!("{why}; nothing sent");
    match why {
        Unusable::Unread(failure) => failure,
        Unusable::Missing(_) => Failure::NoAnswer(said),
        Unusable::Damaged(_) => Failure::CannotRun(said),
    }
}

/// Bills the last period that ended. `host` signs the page.
pub fn run(bill: &Bill, asked: Asked, host: &str, post: &mut Post<'_>) -> Result<(), Failure> {
    let slurm = Slurm::from_env();
    let now = time::now();
    let period = Period::ended_by(days::today(), bill.start_day);
    let key = period.key();
    let (path, _held) = held(bill, "slurm-usage-report --bill")?;
    let (mut record, is_broken) = match Record::read(path.clone()) {
        Err(_) if asked.force || asked.dry_run => (Record::none(path), true),
        read => (read?, false),
    };
    if !asked.force && !asked.dry_run {
        if let Some(at) = record.sending.get(&key) {
            let said = format!("nothing sent: {}; {IT_DID_NOT}", unknown(&key, at));
            return Err(Failure::CannotRun(said));
        }
        if let Some(at) = record.sent.get(&key) {
            output::write(&format!(
                "usage bill: {period} was sent at {}; --force sends it again\n",
                moment(at)
            ))?;
            return record.all_known();
        }
    }
    let maintenance = Maintenance::of_period(
        &slurm,
        (
            &period.before().first.to_string(),
            &days::after(period.last).to_string(),
        ),
        &bill.admin_groups,
        &[],
    )?;
    let runs = hours::runs(&slurm, period, now, &maintenance)?;
    if runs.is_empty() {
        return Err(Failure::NoAnswer(format!(
            "no job ran within {period} by Slurm's accounting database: slurmdbd not ready, or \
             nothing ran; nothing sent"
        )));
    }
    let ledger = match bill.energy.as_str() {
        "" => None,
        path => Some(energy_ledger::config::Config::load(path)?),
    };
    let of = |period| {
        energy(
            ledger.as_ref(),
            &bill.exclude,
            period,
            !bill.groups.is_empty(),
        )
    };
    // By energy the hours go by the ledger's groups, each day's to the one the person had then.
    let hours_of = |runs: &_, period, labs: Option<&Labs>| match labs {
        Some(labs) => hours::by_day(runs, labs),
        None => hours::within(runs, period, false),
    };
    let (power, labs) = of(period).map_err(unusable)?.unzip();
    let labs = labs.flatten();
    let used = hours_of(&runs, period, labs.as_ref());
    let spent = hours::within(&runs, period, true);
    // Where the ledger began within the period before there is no change to show.
    let (power_before, labs_before) = match of(period.before()) {
        Err(Unusable::Missing(_)) => None,
        read => read.map_err(unusable)?,
    }
    .unzip();
    let before = hours::runs(&slurm, period.before(), now, &maintenance)?;
    let before = hours_of(&before, period.before(), labs_before.flatten().as_ref());
    let moved = labs.map(|labs| hours::moves(&labs, &used, &bill.exclude));
    let model = model(
        bill,
        period,
        (&used, &before),
        Figures::sum(spent.hours.values()),
        power.as_ref().map(|now| (now, power_before.as_ref())),
        moved.unwrap_or_default(),
    );
    let page = page(&model, host);
    let base = bill.directory.join(format!("cluster_report_{key}"));
    let named = |ending: &str| PathBuf::from(format!("{}{ending}", base.display()));
    write_atomic(&named(".html"), &page, 0o600)?;
    let (partial, whole) = (named(".xlsx.tmp"), named(".xlsx"));
    let book = xlsx::bytes(&sheets(&model));
    xlsx::put(&partial, &book)?;
    fs::set_permissions(&partial, Permissions::from_mode(0o600))
        .and_then(|()| fs::rename(&partial, &whole))
        .map_err(|error| Failure::file(&partial, error))?;
    if asked.dry_run {
        return output::write(&format!(
            "usage bill: {period} written to {}.html and .xlsx; not sent (--dry-run)\n",
            base.display()
        ));
    }
    let name = format!("cluster_report_{key}");
    let org = if model.org.is_empty() {
        "cluster"
    } else {
        &model.org
    };
    let mail = Mail {
        subject: format!("[{org}] 클러스터 사용량 리포트 ({period})"),
        sender: bill.sender.clone(),
        recipients: bill.recipients.clone(),
        text: body(&model),
        attachments: vec![
            Attachment {
                name: format!("{name}.html"),
                kind: "text/html".to_owned(),
                data: page.clone().into_bytes(),
            },
            Attachment {
                name: format!("{name}.xlsx"),
                kind: WORKBOOK.to_owned(),
                data: book,
            },
        ],
        page,
        message_id: message_id(bill, &model, &key),
    };
    mail.check().map_err(SendError::from)?;
    if is_broken {
        output::write(&format!(
            "usage bill: the record that did not say which bills were sent is kept as {}\n",
            set_aside(&record.path)?.display()
        ))?;
    }
    let at = stamp(now);
    let earlier = record.sending.insert(key.clone(), at.clone());
    record.write()?;
    let refused = match post(&bill.smtp, &mail) {
        Ok(refused) => refused,
        Err(error @ SendError::Unknown(_)) => {
            let said = format!("{error}: {}; {IT_DID_NOT}", unknown(&key, &at));
            return Err(Failure::CannotRun(said));
        }
        Err(error) => {
            // It did not go: the next run sends it, unless an earlier one's is still not known.
            match earlier {
                Some(earlier) => record.sending.insert(key, earlier),
                None => record.sending.remove(&key),
            };
            record.write()?;
            return Err(error.into());
        }
    };
    record.sending.remove(&key);
    record.sent.insert(key, at);
    record.write()?;
    if !refused.is_empty() {
        return Err(Refused(refused).into());
    }
    output::write(&format!(
        "usage bill: {period} sent to {} recipient(s): {} people, {} groups\n",
        bill.recipients.len(),
        model.people,
        model.groups
    ))?;
    record.all_known()
}
