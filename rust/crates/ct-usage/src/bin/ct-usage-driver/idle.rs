//! The calls of the idle GPU rule.

use ct_site::Site;
use ct_slurm::order::SiteOrder;
use ct_slurm::read::{Kind, Reply, parse};
use ct_text::Json;
use ct_text::json::{Style, dumps, object};
use ct_text::number::float;
use ct_usage::idle::{
    Figures, Found, Gpu, Job, Measured, Rule, at_most, idle_for, idle_now, jobs, judge, reach,
    words,
};

use super::{Answer, Call};

fn list<T>(items: &[T], each: impl Fn(&T) -> Json) -> Json {
    Json::List(items.iter().map(each).collect())
}

fn gpu(gpu: &Gpu) -> Json {
    Json::List(vec![gpu.host.as_str().into(), gpu.index.into()])
}

fn figures(figures: &Figures) -> Json {
    let mut each: Vec<(&Gpu, f64)> = figures.iter().map(|(gpu, value)| (gpu, *value)).collect();
    each.sort_by(|(one, _), (other, _)| (&one.host, one.index).cmp(&(&other.host, other.index)));
    let each = each.into_iter();
    let named = each.map(|(gpu, value)| (format!("{} {}", gpu.host, gpu.index), value.into()));
    Json::Map(named.collect())
}

fn job(job: &Job, found: Option<&Found>, now: f64) -> Json {
    let start = job.start.map_or(now, float);
    let mut fields: Vec<(&str, Json)> = vec![
        ("id", job.id.as_str().into()),
        ("label", job.label.as_str().into()),
        ("user", job.user.as_str().into()),
        ("running", job.running.into()),
        ("partition", job.partition.as_str().into()),
        ("qos", job.qos.as_str().into()),
        ("runtime", job.runtime.into()),
        ("awake", job.awake.into()),
        (
            "run",
            Json::List(vec![start.into(), float(job.resumed).into()]),
        ),
        ("gpus", list(&job.gpus, gpu)),
        ("gpu_type", job.gpu_type.as_str().into()),
    ];
    if let Some(found) = found {
        fields.extend([
            ("util", found.recent.into()),
            ("mem_gib", found.memory_gib.into()),
            ("mem_known", found.memory_known.into()),
            ("idle_on", list(&found.idle_on, gpu)),
            ("util_peak", found.highest.into()),
            ("idle", found.idle.into()),
        ]);
    }
    Json::Map(fields.into_iter().collect())
}

/// The jobs as a program reads them of Slurm: what the reader passes over shows.
fn read(call: &Call<'_>) -> Result<Reply, String> {
    let text = dumps(call.at(0), Style::default());
    parse(Kind::JobsDetail, &text, "").map_err(|why| why.to_string())
}

fn listed(call: &Call<'_>) -> Answer {
    let (holding, queued) = jobs(read(call)?.records(), call.float(1), &SiteOrder::load());
    let queued = queued.into_iter().map(|(user, waiting)| {
        let reasons = waiting.reasons.into_iter();
        let entry = [
            ("jobs", waiting.jobs.into()),
            ("gpus", waiting.gpus.into()),
            (
                "reasons",
                Json::Map(reasons.map(|(reason, n)| (reason, n.into())).collect()),
            ),
            ("wait", waiting.wait.into()),
        ];
        (user, object(entry))
    });
    let mut placed: Vec<&Job> = holding.iter().collect();
    placed.sort_by(|one, other| one.place.cmp(&other.place));
    let placed = placed.iter().map(|job| job.id.as_str().into()).collect();
    Ok(Json::List(vec![
        list(&holding, |one| job(one, None, call.float(1))),
        Json::Map(queued.collect()),
        Json::List(placed),
    ]))
}

fn measured(call: &Call<'_>) -> Answer {
    let found = Measured::collect(&call.prometheus(0), call.whole(1)).map_err(|why| why.0)?;
    Ok(object([
        ("util_max", figures(&found.highest)),
        ("util", figures(&found.recent)),
        ("mem_gib", figures(&found.memory_gib)),
    ]))
}

/// What the hourly run finds: each job with what was measured of it, and how long each idle one
/// has been.
fn hourly(call: &Call<'_>) -> Answer {
    let prometheus = call.prometheus(2);
    let rule = Rule {
        window: call.whole(3),
        threshold: call.float(4),
    };
    let (holding, _) = jobs(read(call)?.records(), call.float(1), &SiteOrder::load());
    let measured = Measured::collect(&prometheus, rule.window).map_err(|why| why.0)?;
    let site = Site::load();
    let judged: Vec<(&Job, Found)> = holding
        .iter()
        .map(|job| (job, judge(job, &measured, rule, &site)))
        .collect();
    let idle = judged.iter().filter(|(_, found)| found.idle);
    let idle: Vec<(&Job, &Found)> = idle.map(|(job, found)| (*job, found)).collect();
    let held = idle_for(&idle, &prometheus, rule, call.whole(5)).map_err(|why| why.0)?;
    Ok(Json::List(vec![
        list(&judged, |(one, found)| job(one, Some(found), call.float(1))),
        Json::Map(
            held.into_iter()
                .map(|(id, seconds)| (id, seconds.into()))
                .collect(),
        ),
    ]))
}

pub(super) fn answer(name: &str, call: &Call<'_>) -> Option<Answer> {
    Some(match name {
        "jobs" => listed(call),
        "gpus" => measured(call),
        "idle" => hourly(call),
        "idle_now" => {
            let rule = Rule {
                window: call.whole(1),
                threshold: call.float(2),
            };
            let ids = idle_now(&call.prometheus(0), rule, &Site::load());
            ids.map(|ids| list(&ids, |id| id.as_str().into()))
                .map_err(|why| why.0)
        }
        "rule" => {
            let (hours, threshold) = (call.float(0), call.float(1));
            let language = call.language(2);
            Ok(Json::List(vec![
                at_most(threshold, language).into(),
                words(hours, threshold, language).into(),
                reach(hours).into(),
            ]))
        }
        _ => return None,
    })
}
