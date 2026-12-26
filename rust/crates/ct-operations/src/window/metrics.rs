//! What the alerts read of a window.

use std::collections::BTreeMap;

use ct_prom::textfile::{Series, render};
use ct_sys::exits::Failure;
use ct_sys::files::write_textfile;
use ct_text::number::float_repr;

use super::cluster::Reservation;
use super::jobs::Need;
use super::moment::Moment;
use super::run::Run;
use super::state::Phase;

pub(super) fn write(run: &Run<'_>) -> Result<(), Failure> {
    let config = run.config;
    let own = ("window", config.name.as_str());
    let mut values = BTreeMap::new();
    let mut set = |name: &str, labels: &[(&str, &str)], value: String| {
        let name = format!("maintenance_window_{name}");
        values.insert(Series::new(&name, labels), value);
    };
    let flag = |on: bool| u8::from(on).to_string();
    let now = float_repr(Moment::now().0);
    set("last_success_timestamp_seconds", &[own], now);
    if run.is_set() {
        // On report nothing is closed: the role makes no reservation.
        let needed = run.need() == Need::All && config.acts();
        let reserved = needed
            && match run.reservation() {
                Reservation::There { start, end } => start <= config.start && end >= config.end,
                Reservation::None | Reservation::Unknown => false,
            };
        set("start_timestamp_seconds", &[own], float_repr(run.start.0));
        set("end_timestamp_seconds", &[own], float_repr(run.end().0));
        set("reservation_needed", &[own], flag(needed));
        set("reserved", &[own], flag(reserved));
        set("armed", &[own], flag(config.armed));
        // On report no go-ahead is asked for.
        if config.acts() {
            set("confirmed", &[own], flag(run.is_confirmed()));
        }
        for phase in Phase::ALL {
            let labels = [("phase", phase.word()), own];
            set("phase", &labels, flag(run.state.is(phase)));
        }
        for work in &config.works {
            let label = work.label();
            let labels = [("work", label.as_str()), own];
            set("work_done", &labels, flag(work.is_done(run)));
        }
    }
    write_textfile(&config.textfile, &render(&values), None)
}
