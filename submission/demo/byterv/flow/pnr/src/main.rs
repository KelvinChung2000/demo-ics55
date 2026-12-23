mod fabric;
mod fasm;
mod fast;
mod netlist;
mod phases;
mod place;
mod refine;
mod route;
mod sites;
mod timing;

use fabric::Fabric;
use netlist::Netlist;
use place::{Options, Placer};
use route::Router;
use sites::{SiteId, Sites};
use std::collections::HashMap;
use std::path::Path;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Mutex;
use timing::{Pins, Report, TimingGraph};

struct Settings(HashMap<String, String>);

impl Settings {
    fn parse() -> Settings {
        Settings(
            std::env::args()
                .skip(1)
                .map(|arg| {
                    let (key, value) = arg.split_once('=').unwrap_or_else(|| panic!("{arg}: write arguments as key=value"));
                    (key.to_string(), value.to_string())
                })
                .collect(),
        )
    }
    fn text(&self, key: &str) -> &str {
        self.0.get(key).unwrap_or_else(|| panic!("argument {key}=... is missing"))
    }
    fn number(&self, key: &str) -> f64 {
        self.text(key).parse().unwrap_or_else(|_| panic!("argument {key} must be a number"))
    }
}

fn parallel<T: Send, F: Fn(usize) -> T + Sync>(count: usize, threads: usize, job: F) -> Vec<T> {
    let next = AtomicUsize::new(0);
    let results: Vec<Mutex<Option<T>>> = (0..count).map(|_| Mutex::new(None)).collect();
    std::thread::scope(|scope| {
        for _ in 0..threads.min(count) {
            scope.spawn(|| loop {
                let i = next.fetch_add(1, Ordering::Relaxed);
                if i >= count {
                    break;
                }
                let value = job(i);
                *results[i].lock().expect("result lock") = Some(value);
            });
        }
    });
    results.into_iter().map(|slot| slot.into_inner().expect("result lock").expect("result")).collect()
}

type Routing<'a> = Option<(&'a TimingGraph, &'a [timing::ConnDelay], &'a [u32])>;

fn describe(netlist: &Netlist, sites: &Sites, site_of: &[SiteId], report: &Report, routing: Routing) {
    for path in &report.paths {
        describe_path(netlist, sites, site_of, path, routing);
    }
}

fn describe_path(netlist: &Netlist, sites: &Sites, site_of: &[SiteId], path: &timing::Path, routing: Routing) {
    let mut last: Option<i64> = None;
    let mut previous = None;
    println!("path {} levels, {} ps, in p{}", path.steps.len() - 1, path.steps.last().and_then(|s| s.at).expect("path with an end"), path.phase);
    for timing::Step { cell, at } in &path.steps {
        let site = site_of[*cell];
        let tile = sites.tiles[site];
        let label = match netlist.logic(*cell).and_then(|l| l.output) {
            Some(net) => &netlist.nets[net].name,
            None => &netlist.cells[*cell].name,
        };
        let hop = routing.zip(previous).and_then(|((graph, delay, floor), driver)| {
            let inputs = &graph.inputs[*cell];
            let (_, conn) = inputs.iter().find(|(_, c)| netlist.nets[graph.connections[*c].net].driver.is_some_and(|d| d.0 == driver))?;
            let fanout = netlist.nets[graph.connections[*conn].net].sinks.len();
            Some(format!("routed {} estimate {} fanout {fanout}", delay[*conn].to_out, floor[*conn]))
        });
        let time = at.map_or("-".to_string(), |at| at.to_string());
        let step = at.zip(last).map_or("-".to_string(), |(at, last)| (at - last).to_string());
        println!("  {time:>6} +{step:>5}  X{}Y{}.{}  {label}  {}", tile.x, tile.y, sites.letter(site), hop.unwrap_or_default());
        last = *at;
        previous = Some(*cell);
    }
}

struct Finished {
    seed: usize,
    placed: u32,
    routed: u32,
    first_pass: u32,
    overused: usize,
    site_of: Vec<SiteId>,
    fasm: String,
    report: Report,
    delay: Vec<timing::ConnDelay>,
    floor: Vec<u32>,
}

fn sweep(settings: &Settings, sites: &Sites, threads: usize) {
    let paths: Vec<&str> = settings.text("sweep").split(',').collect();
    let mut ranked = parallel(paths.len(), threads, |i| {
        let netlist = Netlist::load(Path::new(paths[i]));
        let graph = TimingGraph::build(&netlist, sites, settings.number("masking") != 0.0);
        let runs = settings.number("seeds") as u64;
        let periods: Vec<u32> = (1..=runs)
            .map(|seed| {
                let options = Options {
                    seed,
                    effort: settings.number("effort"),
                    sharpness: settings.number("sharpness") as f32,
                    wire_weight: settings.number("wire"),
            momentum: settings.number("momentum"),
            growth: settings.number("growth"),
            heat: settings.number("heat"),
                };
                let mut placer = Placer::new(&netlist, sites, &graph, options);
                let annealed = placer.run();
                match settings.number("settle") as usize {
                    0 => annealed,
                    _ if placer.conflicts() > 0.0 => annealed,
                    steps => placer.settle(steps, settings.number("margin")),
                }
            })
            .collect();
        (periods.iter().sum::<u32>() / periods.len() as u32, netlist.cells.len(), paths[i])
    });
    ranked.sort_unstable();
    for (period, cells, path) in ranked {
        println!("{:.3} {cells} {path}", period as f64 / 1000.0);
    }
}

fn main() {
    let settings = Settings::parse();
    let threads = settings.number("threads") as usize;
    let fabric = Fabric::load(Path::new(settings.text("model")));
    if settings.0.contains_key("sweep") {
        return sweep(&settings, &Sites::build(&fabric, threads, settings.number("skew") != 0.0), threads);
    }
    let netlist = Netlist::load(Path::new(settings.text("netlist")));
    let sites = Sites::build(&fabric, threads, settings.number("skew") != 0.0);
    let graph = TimingGraph::build(&netlist, &sites, settings.number("masking") != 0.0);
    println!("{} cells, {} nets, {} chains", netlist.cells.len(), netlist.nets.len(), netlist.chains.len());
    if settings.0.contains_key("phases") {
        println!("{}", phases::summary(&netlist, &graph.phases));
        return;
    }
    if let Some(fasm) = settings.0.get("time") {
        let options = Options { seed: 0, effort: 0.0, sharpness: 1.0, wire_weight: 0.0, momentum: 0.0, growth: 1.0, heat: 0.0 };
        let mut placer = Placer::new(&netlist, &sites, &graph, options);
        placer.resume(Path::new(settings.text("start")));
        let mut router = Router::new(&fabric, &netlist, &sites, &graph, &placer.site_of);
        router.load(&std::fs::read_to_string(fasm).expect("read FASM"));
        let report = router.analyse(settings.number("paths") as usize);
        describe(&netlist, &sites, &placer.site_of, &report, None);
        println!("{fasm}: {:.3} ns", report.period as f64 / 1000.0);
        return;
    }
    let first_seed = settings.number("seed") as usize;
    let seeds = settings.number("seeds") as usize;
    let keep = settings.number("keep") as usize;
    let mut placed = parallel(seeds, threads, |i| {
        let options = Options {
            seed: (first_seed + i) as u64,
            effort: settings.number("effort"),
            sharpness: settings.number("sharpness") as f32,
            wire_weight: settings.number("wire"),
            momentum: settings.number("momentum"),
            growth: settings.number("growth"),
            heat: settings.number("heat"),
        };
        let mut placer = Placer::new(&netlist, &sites, &graph, options);
        let annealed = if let Some(start) = settings.0.get("start") { placer.resume(Path::new(start)) } else { placer.run() };
        let conflicts = placer.conflicts();
        let steps = settings.number("settle") as usize;
        let start = std::time::Instant::now();
        let period = if steps > 0 && conflicts == 0.0 { placer.settle(steps, settings.number("margin")) } else { annealed };
        eprintln!("seed {}: annealed {annealed}, settled {period} in {:.1} s", first_seed + i, start.elapsed().as_secs_f64());
        eprintln!("seed {}: placed {:.3} ns, {conflicts} control conflicts", first_seed + i, period as f64 / 1000.0);
        (period, conflicts, first_seed + i, placer.site_of.clone())
    });
    placed.retain(|p| p.1 == 0.0);
    placed.sort_by_key(|p| p.0);
    placed.truncate(keep);
    assert!(!placed.is_empty(), "every placement has control conflicts; raise effort= or seeds=");
    let mut finished = parallel(placed.len(), threads, |i| {
        let (period, _, seed, site_of) = &placed[i];
        let globals = [
            fasm::clock_tree(&fabric, &netlist, &sites, site_of),
            fasm::reset_tree(&fabric, &netlist, &sites, site_of),
        ];
        let mut router = Router::new(&fabric, &netlist, &sites, &graph, site_of);
        for global in &globals {
            for wire in &global.wires {
                router.reserve(*wire);
            }
        }
        let estimated = {
            let options = Options { seed: 0, effort: 0.0, sharpness: 1.0, wire_weight: 0.0, momentum: 0.0, growth: 1.0, heat: 0.0 };
            let mut placer = Placer::new(&netlist, &sites, &graph, options);
            placer.site_of.clone_from(site_of);
            let delays = placer.delays();
            router.floor = delays.iter().map(|d| d.to_out).collect();
            router.exponent = settings.number("exponent") as f32;
            router.memory = settings.number("memory") as f32;
            let estimated = graph.analyse(&netlist, &sites, site_of, &delays, Pins::Estimated, settings.number("placed") as usize);
            if i == 0 {
                println!("placement estimate");
                describe(&netlist, &sites, site_of, &estimated, None);
            }
            estimated
        };
        let outcome = router.run(&estimated, 80, placed.len() == 1);
        let first_pass = outcome.report.period;
        let report = if outcome.overused == 0 {
            router.polish(6);
            router.checkpoint();
            if settings.number("refine") > 0.0 {
                refine::refine(&mut router, &netlist, &sites, *seed as u64, settings.number("refine"), *seed);
            }
            router.analyse(settings.number("paths") as usize)
        } else {
            outcome.report
        };
        eprintln!(
            "seed {seed}: placed {:.3}, routed {:.3}, polished {:.3} ns, {} overused",
            *period as f64 / 1000.0,
            first_pass as f64 / 1000.0,
            report.period as f64 / 1000.0,
            outcome.overused
        );
        let text = if outcome.overused == 0 {
            let mut globals = vec![
                fasm::clock_tree(&fabric, &netlist, &sites, &router.site_of),
                fasm::reset_tree(&fabric, &netlist, &sites, &router.site_of),
            ];
            globals.extend(fasm::enable_trees(&fabric, &netlist, &sites, &router.site_of));
            fasm::write(&fabric, &netlist, &sites, &graph, &router.site_of, &router, &globals)
        } else {
            String::new()
        };
        Finished {
            seed: *seed,
            placed: *period,
            routed: report.period,
            first_pass,
            overused: outcome.overused,
            site_of: router.site_of.clone(),
            fasm: text,
            report,
            delay: router.delay.clone(),
            floor: router.floor.clone(),
        }
    });
    finished.retain(|f| f.overused == 0);
    finished.sort_by_key(|f| f.routed);
    let best = finished.first().expect("no placement routed without overuse");
    println!(
        "best seed {}: placed {:.3} ns, routed {:.3} ns, polished {:.3} ns, {:.2} MHz",
        best.seed,
        best.placed as f64 / 1000.0,
        best.first_pass as f64 / 1000.0,
        best.routed as f64 / 1000.0,
        1e6 / best.routed as f64
    );
    describe(&netlist, &sites, &best.site_of, &best.report, Some((&graph, &best.delay, &best.floor)));
    std::fs::write(settings.text("out"), &best.fasm).expect("write FASM");
    let mut placement = String::new();
    for (id, cell) in netlist.cells.iter().enumerate() {
        let site = best.site_of[id];
        placement += &format!("X{}Y{}.{} {}\n", sites.tiles[site].x, sites.tiles[site].y, sites.letter(site), cell.name);
    }
    std::fs::write(format!("{}.place", settings.text("out")), placement).expect("write placement");
}
