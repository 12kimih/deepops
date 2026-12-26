//! A maintenance window carried out at its start with nobody at the keyboard.
//!
//! A window is stated once, in the site's schedule: its start and end, and the works it carries.
//! From that come the Slurm reservation (no job starts that would still run at the start), this
//! program's run, its lines in Slack and the docs' notice. Each work says what it needs stopped,
//! and the window stops the union and nothing more.
//!
//! **A window takes nothing without a person's go-ahead given for it as it stands.** `confirm`, run
//! by an administrator, records who said so for this start, this end and these works. Every step
//! that takes something (a cancel, an end of sessions, a work, an extension) asks
//! [`run::Run::take`] right before it does, whoever started it and whatever the state file says of
//! how far the window came: the window is confirmed as it stands, begun, not past its end, not
//! over. At a start not confirmed it is called off. One that loses its go-ahead under way takes
//! nothing more and keeps its reservation until the end that was confirmed, for work may be half
//! done on the nodes.
//!
//! At a confirmed start the run cancels the jobs the works need gone and carries each work in
//! order, each only once what it needs stopped is seen stopped. A work that finds anything
//! unexpected is skipped, with nothing repaired; a state nobody can vouch for holds the cluster
//! closed and calls the administrators. Then it proves that logins work, removes the reservation and
//! says the end. Nothing here touches sshd, its settings or the PAM stack, and no login is refused:
//! the window cannot lock anyone out.

mod asked;
mod cluster;
mod config;
mod host;
mod jobs;
mod life;
mod metrics;
mod moment;
mod people;
mod run;
mod sessions;
mod state;
mod stop;
mod text;
mod works;

use std::env;
use std::process::ExitCode;
use std::time::Duration;

use ct_cli::run_main;
use ct_sys::exits::{CANNOT_RUN, Failure, OK};
use ct_sys::files::{self, Hold};
use ct_sys::{accounts, output, signals};
use ct_text::json::{Style, dumps};
use ct_text::number;
use ct_text::text::all_digits;
use signal_hook::consts::SIGTERM;
use signal_hook::low_level::emulate_default_handler;

use config::Config;
use run::Run;
use stop::Stop;
use works::Work;

const NAME: &str = "maintenance-window";
const USAGE: &str = "    maintenance-window CONFIG tick      every few minutes: the metrics, the notices to
                                        people whose jobs it will cancel, and the run
                                        when the window's start has come
    maintenance-window CONFIG works     the works now (an administrator's command, when
                                        the works are not armed), what it takes said first;
                                        only of a confirmed window between its start and end
    maintenance-window CONFIG check     what would refuse a work now or hold the window's end; changes nothing
    maintenance-window CONFIG needs     what the works need stopped, as JSON (the role
                                        reserves the nodes only when all jobs must stop)
    maintenance-window CONFIG confirm   an administrator's go-ahead: the window runs at its
                                        start only once given (see below)
    maintenance-window CONFIG extend MINUTES
                                        the window's end moved MINUTES past it,
                                        while the administrators' own work is under way
    maintenance-window CONFIG call-off  the window ended as it stands and the cluster open:
                                        nothing more is stopped or done";
/// How long an administrator's command waits for a look of the timer to end.
const PATIENCE: Duration = Duration::from_secs(30);
/// The status of a check that found something.
const REFUSED: u8 = 1;

#[derive(Debug, Clone, Copy, PartialEq)]
enum Command {
    Tick,
    Works,
    Check,
    Needs,
    Confirm,
    CallOff,
    /// By so many minutes.
    Extend(f64),
}

impl Command {
    /// The command, and its name for whoever waits for it to end.
    fn read(arguments: &[String]) -> Option<(Self, &str)> {
        let word = arguments.first()?;
        let command = match (word.as_str(), arguments.get(1..)?) {
            ("tick", []) => Command::Tick,
            ("works", []) => Command::Works,
            ("check", []) => Command::Check,
            ("needs", []) => Command::Needs,
            ("confirm", []) => Command::Confirm,
            ("call-off", []) => Command::CallOff,
            ("extend", [minutes]) if all_digits(minutes) => {
                let minutes = number::parse_float(minutes).filter(|&minutes| minutes > 0.0)?;
                Command::Extend(minutes)
            }
            _ => return None,
        };
        Some((command, word))
    }
}

#[expect(
    clippy::needless_pass_by_value,
    reason = "the binary hands each program its words"
)]
pub(crate) fn main(arguments: Vec<String>) -> ExitCode {
    let asked = arguments.split_first();
    let asked = asked.and_then(|(path, rest)| Some((path, Command::read(rest)?)));
    let Some((path, (command, word))) = asked else {
        output::say(USAGE);
        return ExitCode::from(CANNOT_RUN);
    };
    run_main(NAME, || {
        // A work takes back what it had begun, at a stop and at the end of the unit's time too.
        signals::catch_terminate().map_err(|error| Failure::File { path: None, error })?;
        let done = act(path, command, word);
        if let Err(Failure::Stopped { signal }) = &done
            && i32::from(*signal) == SIGTERM
        {
            // It ends as SIGTERM ends any program; it does not come back.
            drop(emulate_default_handler(SIGTERM));
        }
        done
    })
}

fn act(path: &str, command: Command, word: &str) -> Result<u8, Failure> {
    let config = Config::load(path)?;
    match command {
        Command::Check => {
            let refused = Run::new(&config)?.check()?;
            return Ok(if refused { REFUSED } else { OK });
        }
        Command::Needs => {
            let style = Style {
                sort_keys: true,
                ..Style::default()
            };
            let needs = Run::new(&config)?.outstanding();
            output::write(&(dumps(&needs, style) + "\n"))?;
            return Ok(OK);
        }
        _ => {}
    }
    // One process carries a window at a time, and the state is read under the lock: what another
    // run wrote until now is in it. The lock goes with the process, however it ends, so a phase
    // "running" read under it is a run that was interrupted.
    let patience = if command == Command::Tick {
        Duration::ZERO
    } else {
        PATIENCE
    };
    let _turn = match files::hold(&config.state_file, word, patience)? {
        Hold::Ours(turn) => turn,
        Hold::Theirs(_) if command == Command::Tick => return Ok(OK),
        Hold::Theirs(holder) => {
            return Err(Failure::CannotRun(format!(
                "the window is being carried by {holder}: nothing done"
            )));
        }
    };
    let mut run = Run::new(&config)?;
    if command == Command::Tick {
        return run.tick();
    }
    if !run.is_set() {
        return Err(Failure::CannotRun(format!("{path}: no window is set")));
    }
    obey(&mut run, command).map_err(Stop::failure)
}

/// What an administrator asked of a window that is set.
fn obey(run: &mut Run<'_>, command: Command) -> Result<u8, Stop> {
    let who = env::var("SUDO_USER").ok().filter(|who| !who.is_empty());
    let who = who.unwrap_or_else(accounts::me);
    let start = &run.config.start;
    let said = match command {
        Command::CallOff => {
            run.called_off(&who)?;
            format!("called off by {who}: {start}; the cluster is open")
        }
        Command::Confirm => {
            run.confirm(&who)?;
            let works: Vec<String> = run.config.works.iter().map(Work::label).collect();
            let (end, works) = (&run.config.end, works.join("; "));
            format!("confirmed by {who}: {start} to {end}, {works}")
        }
        Command::Extend(minutes) => {
            run.extend_by(minutes)?;
            format!("the window ends {}", run.state.end())
        }
        Command::Works | Command::Tick | Command::Check | Command::Needs => {
            return Ok(run.works()?);
        }
    };
    output::write(&(said + "\n"))?;
    Ok(OK)
}
