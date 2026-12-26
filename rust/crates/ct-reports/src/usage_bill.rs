//! Each period's CPU and GPU hours of every person and group, mailed as a bill.
//!
//! A period runs from one day of a month to the day before the same day of the next; a run bills
//! the last one that has ended, once. A run of a job that crosses an edge counts the part within:
//! its elapsed time (which leaves out time suspended) in the share of its wall time inside. The
//! administrators' maintenance is in nobody's figure and has a line of its own, so that the totals
//! still add up. Billed by energy, each group's last figure is its share of what the energy
//! ledger measured, and a day the ledger lacks refuses the bill.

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

use ct_notify::mail::{Attachment, Mail, Refusal, Refused, SendError, Smtp};
use ct_slurm::Slurm;
use ct_sys::exits::Failure;
use ct_sys::files::write_atomic;
use ct_sys::{output, time};
use ct_text::Json;
use ct_text::json::{Map, Style, dumps, object, parse};
use ct_text::text;

use crate::accounting::Maintenance;
use crate::energy_ledger::Unusable;
use crate::{days, energy_ledger, words, xlsx};

pub use book::sheets;
pub use config::{Bill, Rates};
pub use hours::{Figures, Used, tally};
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
const WORKBOOK: &str = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";

/// The record of the bills sent: when, by the period's key.
struct Sent {
    path: PathBuf,
    periods: Map,
}

impl Sent {
    /// The record; none yet where there is no file. A file that does not say is a failure: a bill
    /// that went out would be mailed again.
    fn read(path: PathBuf) -> Result<Self, Failure> {
        let text = match fs::read(&path) {
            Ok(bytes) => bytes,
            Err(error) if error.kind() == io::ErrorKind::NotFound => {
                return Ok(Sent {
                    path,
                    periods: Map::new(),
                });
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
        match kept.find("sent") {
            Some(Json::Map(periods)) => Ok(Sent {
                periods: periods.clone(),
                path,
            }),
            Some(_) => Err(Self::unread(&path, "TypeError", "its sent is no object")),
            None => Err(Self::unread(&path, "KeyError", "'sent'")),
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
        let whole = object([("sent", Json::Map(self.periods.clone()))]);
        write_atomic(&self.path, &dumps(&whole, KEPT), 0o600)
    }
}

/// Makes the bills' own directory, which nobody else may enter.
fn make_directory(path: &Path) -> Result<(), Failure> {
    let failed = |error| Failure::file(path, error);
    if let Some(above) = path.parent() {
        fs::create_dir_all(above).map_err(failed)?;
    }
    match DirBuilder::new().mode(0o700).create(path) {
        Err(error) if error.kind() == io::ErrorKind::AlreadyExists && path.is_dir() => Ok(()),
        made => made.map_err(failed),
    }
}

/// Each group's energy in a period, as the ledger reports it: None where the bill uses none, an
/// error with the days the ledger lacks.
fn energy(
    config: Option<&energy_ledger::config::Config>,
    exclude: &BTreeSet<String>,
    period: Period,
) -> Result<Option<Power>, Unusable> {
    let Some(config) = config else {
        return Ok(None);
    };
    let days = energy_ledger::period(config, period.first, period.last)?;
    let how = (config.pool_split, config.bill_figure.as_str());
    Ok(Some(Power::of(&energy_ledger::report::report(
        &days, how, exclude,
    ))))
}

fn unusable(why: &Unusable) -> Failure {
    let said = format!("{why}; nothing sent");
    match why {
        Unusable::Missing(_) => Failure::NoAnswer(said),
        Unusable::Damaged(_) => Failure::CannotRun(said),
    }
}

/// Bills the last period that ended. `host` signs the page.
pub fn run(bill: &Bill, asked: Asked, host: &str, post: &mut Post<'_>) -> Result<(), Failure> {
    let slurm = Slurm::from_env();
    let now = time::now();
    let period = Period::ended_by(days::today(), bill.start_day);
    let path = bill.directory.join("state.json");
    let mut sent = match Sent::read(path.clone()) {
        Err(_) if asked.force || asked.dry_run => Sent {
            path,
            periods: Map::new(),
        },
        read => read?,
    };
    if let Some(at) = sent.periods.get(&period.key())
        && !asked.force
        && !asked.dry_run
    {
        let at = at.as_str().map_or_else(|| at.repr(), str::to_owned);
        return output::write(&format!(
            "usage bill: {period} was sent at {at}; --force sends it again\n"
        ));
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
    let used = hours::within(&runs, period, false);
    let spent = hours::within(&runs, period, true);
    let before = hours::runs(&slurm, period.before(), now, &maintenance)?;
    let before = hours::within(&before, period.before(), false);
    let ledger = match bill.energy.as_str() {
        "" => None,
        path => Some(energy_ledger::config::Config::load(path)?),
    };
    let power = energy(ledger.as_ref(), &bill.exclude, period).map_err(|why| unusable(&why))?;
    // Where the ledger began within the period before there is no change to show.
    let power_before = match energy(ledger.as_ref(), &bill.exclude, period.before()) {
        Err(Unusable::Missing(_)) => None,
        read => read.map_err(|why| unusable(&why))?,
    };
    let model = model(
        bill,
        period,
        (&used, &before),
        Figures::sum(spent.values()),
        power.as_ref().map(|now| (now, power_before.as_ref())),
    );
    let page = page(&model, host);
    make_directory(&bill.directory)?;
    let base = bill
        .directory
        .join(format!("cluster_report_{}", period.key()));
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
    let name = format!("cluster_report_{}", period.key());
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
    };
    // BUG(port): what is sent is written down only afterwards. A run that ends in between, or cannot
    // write, leaves the next one to mail the same bill again.
    let refused = post(&bill.smtp, &mail)?;
    let at = time::iso_second(time::local(ct_text::number::truncate(now)));
    sent.periods.insert(period.key(), at.into());
    sent.write()?;
    if !refused.is_empty() {
        return Err(Refused(refused).into());
    }
    output::write(&format!(
        "usage bill: {period} sent to {} recipient(s): {} people, {} groups\n",
        bill.recipients.len(),
        model.people,
        model.groups
    ))
}
