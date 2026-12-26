//! The functions of this crate that no command calls, for the judge beside the Python's
//! (judge/driver.py): `ct-storage-driver MODULE FUNCTION ARGUMENTS`, the arguments a JSON list.

use std::path::Path;
use std::process::ExitCode;

use ct_cli::{own_arguments, run_main};
use ct_site::Site;
use ct_site::people::People;
use ct_storage::logins;
use ct_storage::private_dirs::{PARENT, activate, active, deactivate, in_login_stack, migrate};
use ct_storage::shared_data::{file_name, is_public};
use ct_storage::shared_data_adopt::part_sizes;
use ct_sys::exits::{Failure, OK};
use ct_sys::output;
use ct_text::Json;
use ct_text::json::{Style, dumps, parse};

fn texts(value: &Json) -> Vec<String> {
    let items = value.items().iter();
    items.map(|item| item.text().to_owned()).collect()
}

fn each(values: &[Json], answer: impl Fn(&Json) -> Json) -> Json {
    Json::List(values.iter().map(answer).collect())
}

fn called(function: &str, given: &[Json]) -> Result<String, Failure> {
    let at = |i: usize| given.get(i).unwrap_or(&Json::Null);
    let path = Path::new(at(0).text());
    let said = match function {
        "migrate" => {
            let people = People::of_host(&Site::load());
            let (paths, excluded, nested) = (texts(at(0)), texts(at(1)), texts(at(2)));
            return Ok(migrate(&paths, &excluded, &nested, &people, PARENT)?.written());
        }
        "activate" => activate(path, at(1).text())?.into(),
        "deactivate" => {
            deactivate(path)?;
            Json::Null
        }
        "active" => active(path).into(),
        "in_login_stack" => in_login_stack(path).into(),
        "problem_each" => each(given, |name| {
            logins::value_problem(name).unwrap_or_default().into()
        }),
        "file_name_each" => each(given, |url| file_name(url.text()).into()),
        "public_address_each" => each(given, |address| {
            address.text().parse().is_ok_and(is_public).into()
        }),
        "part_sizes_each" => each(given, |asked| {
            let number = |i: usize| asked.items().get(i).and_then(Json::as_int);
            part_sizes(number(0).unwrap_or(0), number(1).unwrap_or(0)).into()
        }),
        _ => return Err(Failure::CannotRun(format!("no function {function}"))),
    };
    let style = Style {
        indent: Some(1),
        sort_keys: true,
        ..Style::default()
    };
    Ok(dumps(&said, style))
}

fn main() -> ExitCode {
    let words = own_arguments();
    let [module, function, arguments] = words.as_slice() else {
        output::say("usage: ct-storage-driver MODULE FUNCTION ARGUMENTS");
        return ExitCode::from(ct_sys::exits::CANNOT_RUN);
    };
    run_main(module, || {
        let given = parse(arguments).map_err(|error| Failure::CannotRun(error.to_string()))?;
        output::write(&(called(function, given.items())? + "\n"))?;
        Ok(OK)
    })
}
