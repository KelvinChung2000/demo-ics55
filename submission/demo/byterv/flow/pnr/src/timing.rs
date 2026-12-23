use crate::netlist::{Carry, CellId, Kind, NetId, Netlist, Port};
use crate::phases::{self, PhaseTable, PHASES};
use crate::sites::*;

pub type ConnId = usize;

#[derive(Clone, Copy, Debug)]
pub struct Connection {
    pub net: NetId,
    pub sink: usize,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Node {
    Output(CellId),
    CarryOut(CellId),
}

struct Gate {
    cell: CellId,
    selects: Vec<ConnId>,
}

pub struct TimingGraph {
    pub connections: Vec<Connection>,
    pub first: Vec<ConnId>,
    pub inputs: Vec<Vec<(Port, ConnId)>>,
    order: Vec<Node>,
    pub timed: Vec<bool>,
    drivers: Vec<Option<(CellId, u32)>>,
    gates: Vec<Option<Gate>>,
    pub phases: PhaseTable,
}

#[derive(Clone, Copy, Default, Debug)]
pub struct ConnDelay {
    pub to_out: u32,
    pub to_carry: u32,
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Pins {
    Estimated,
    Routed,
}

pub struct Step {
    pub cell: CellId,
    pub at: Option<i64>,
}

pub struct Path {
    pub phase: usize,
    pub steps: Vec<Step>,
}

pub struct Report {
    pub period: u32,
    pub criticality: Vec<f32>,
    pub paths: Vec<Path>,
    pub slack: Vec<i64>,
}

const RANK_PENALTY: [i64; 4] = [0, 60, 200, 450];
const FAR: i64 = i64::MAX / 4;
const EARLY: i64 = -FAR;

#[derive(Clone, Copy)]
struct Arrival {
    at: i64,
    cycles: i64,
}

const START: Arrival = Arrival { at: EARLY, cycles: 0 };

impl Arrival {
    fn plus(self, delay: i64) -> Arrival {
        Arrival { at: self.at + delay, cycles: self.cycles }
    }
    fn later(self, other: Arrival) -> Arrival {
        if other.at > self.at {
            other
        } else {
            self
        }
    }
}

struct Forward {
    out: Vec<Arrival>,
    carry: Vec<Arrival>,
    data: Vec<Arrival>,
    penalty: Vec<i64>,
}

struct Context<'a> {
    graph: &'a TimingGraph,
    netlist: &'a Netlist,
    carry_to_out: Vec<i64>,
    carry_to_carry: Vec<i64>,
    clock: Vec<i64>,
    delay: &'a [ConnDelay],
    pins: Pins,
}

#[derive(Clone, Copy)]
struct End {
    arrival: Arrival,
    phase: usize,
    cell: CellId,
    conn: Option<ConnId>,
}

impl TimingGraph {
    pub fn build(netlist: &Netlist, sites: &Sites, masking: bool) -> TimingGraph {
        let mut connections = Vec::new();
        let mut first = Vec::new();
        let mut inputs = vec![Vec::new(); netlist.cells.len()];
        let mut timed = Vec::new();
        let mut drivers = Vec::new();
        for (id, net) in netlist.nets.iter().enumerate() {
            first.push(connections.len());
            for (k, sink) in net.sinks.iter().enumerate() {
                inputs[sink.cell].push((sink.port, connections.len()));
                timed.push(net.driver.is_some_and(|(cell, _)| {
                    netlist.logic(cell).is_none_or(|l| l.ff || l.carry != Carry::None || l.inputs.iter().any(Option::is_some))
                }));
                drivers.push(net.driver.map(|(cell, pin)| {
                    let launch = match &netlist.cells[cell].kind {
                        Kind::Logic(_) => CLOCK_TO_OUT,
                        Kind::Macc(block) => {
                            sites.macc_clock_to_out[block.outputs[pin as usize].0[1..].parse::<usize>().expect("Q index")]
                        }
                        Kind::Pad(_) => sites.pad_clock_to_out,
                        Kind::Buffer(_) => unreachable!("a global buffer drives no routed net"),
                    };
                    (cell, launch)
                }));
                connections.push(Connection { net: id, sink: k });
            }
        }
        first.push(connections.len());
        let mut order = Vec::new();
        let mut state = vec![[0u8; 2]; netlist.cells.len()];
        for cell in 0..netlist.cells.len() {
            visit(netlist, Node::Output(cell), &mut state, &mut order);
            visit(netlist, Node::CarryOut(cell), &mut state, &mut order);
        }
        let gates = connections
            .iter()
            .map(|connection| {
                let sink = netlist.nets[connection.net].sinks[connection.sink];
                let selects = netlist.gated.get(&sink.cell).filter(|_| sink.port == Port::Lut(2))?;
                let (cell, _) = netlist.nets[connection.net].driver.expect("driven select LUT");
                assert!(netlist.logic(cell).is_some_and(|l| !l.ff), "the select LUT {} is not combinational", netlist.cells[cell].name);
                let selects = inputs[cell].iter().filter(|(_, c)| selects.contains(&connections[*c].net)).map(|(_, c)| *c).collect();
                Some(Gate { cell, selects })
            })
            .collect();
        let phases = phases::analyse(netlist, &order, &connections, masking);
        TimingGraph { connections, first, inputs, order, timed, drivers, gates, phases }
    }

    pub fn analyse(&self, netlist: &Netlist, sites: &Sites, site_of: &[SiteId], delay: &[ConnDelay], pins: Pins, traced: usize) -> Report {
        let (carry_to_out, carry_to_carry) = (at_sites(&sites.carry_to_out, site_of), at_sites(&sites.carry_to_carry, site_of));
        let context = Context { graph: self, netlist, carry_to_out, carry_to_carry, clock: sites.clocks(site_of), delay, pins };
        let mut period = 9000;
        let mut forwards;
        loop {
            forwards = (0..PHASES).map(|phase| context.forward(phase, period)).collect::<Vec<Forward>>();
            let mut worst = START;
            for (phase, forward) in forwards.iter().enumerate() {
                context.ends(phase, forward, &mut |end| worst = worst.later(end.arrival));
            }
            let next = (worst.at + worst.cycles * period + worst.cycles) / (worst.cycles + 1);
            if (next - period).abs() <= 1 {
                break;
            }
            period = next;
        }
        let mut slack = vec![FAR; self.connections.len()];
        for (phase, forward) in forwards.iter().enumerate() {
            context.backward(phase, forward, period, &mut slack);
        }
        let criticality = slack.iter().map(|s| (1.0 - (*s as f64 / period as f64)).clamp(0.0, 1.0) as f32).collect();
        let paths = if traced > 0 { context.worst_paths(&forwards, traced) } else { vec![] };
        Report { period: period as u32, criticality, paths, slack }
    }

    pub fn topological(&self) -> impl Iterator<Item = (CellId, bool)> + '_ {
        self.order.iter().map(|node| match node {
            Node::Output(cell) => (*cell, false),
            Node::CarryOut(cell) => (*cell, true),
        })
    }

    pub fn selects(&self, conn: ConnId) -> Option<&[ConnId]> {
        self.gates[conn].as_ref().map(|gate| gate.selects.as_slice())
    }

    pub fn excess(&self, netlist: &Netlist, sites: &Sites, site_of: &[SiteId], delay: &[ConnDelay], target: i64) -> f64 {
        let (carry_to_out, carry_to_carry) = (at_sites(&sites.carry_to_out, site_of), at_sites(&sites.carry_to_carry, site_of));
        let context = Context { graph: self, netlist, carry_to_out, carry_to_carry, clock: sites.clocks(site_of), delay, pins: Pins::Routed };
        let mut total = 0.0;
        for phase in 0..PHASES {
            let forward = context.forward(phase, target);
            context.ends(phase, &forward, &mut |end| {
                let over = (end.arrival.at - target).max(0) as f64 / 100.0;
                total += over * over * over;
            });
        }
        total
    }
}

fn visit(netlist: &Netlist, node: Node, state: &mut Vec<[u8; 2]>, order: &mut Vec<Node>) {
    let (cell, side) = match node {
        Node::Output(cell) => (cell, 0),
        Node::CarryOut(cell) => (cell, 1),
    };
    match state[cell][side] {
        2 => return,
        1 => panic!("combinational loop through {}", netlist.cells[cell].name),
        _ => state[cell][side] = 1,
    }
    if let Some(logic) = netlist.logic(cell) {
        if side == 1 || !logic.ff {
            for net in logic.inputs.iter().flatten() {
                if let Some((driver, _)) = netlist.nets[*net].driver {
                    visit(netlist, Node::Output(driver), state, order);
                }
            }
            if let Carry::From(previous) = logic.carry {
                visit(netlist, Node::CarryOut(previous), state, order);
            }
        }
    }
    state[cell][side] = 2;
    order.push(node);
}

fn at_sites(delays: &[u32], site_of: &[SiteId]) -> Vec<i64> {
    site_of.iter().map(|site| delays.get(*site).copied().unwrap_or(0) as i64).collect()
}

fn is_operand(port: Port) -> bool {
    matches!(port, Port::Lut(1) | Port::Lut(2))
}

impl Context<'_> {
    fn arrival(&self, conn: ConnId, forward: &Forward) -> Arrival {
        match self.graph.drivers[conn] {
            Some((cell, launch)) if self.netlist.logic(cell).is_none() => Arrival { at: launch as i64 + self.clock[cell], cycles: 0 },
            Some((cell, _)) => forward.out[cell],
            None => START,
        }
    }

    fn into_carry(&self, conn: ConnId, forward: &Forward) -> Arrival {
        match &self.graph.gates[conn] {
            None => self.arrival(conn, forward),
            Some(gate) => gate.selects.iter().fold(START, |latest, select| {
                let step = self.delay[*select].to_out as i64 + forward.penalty[*select];
                latest.later(self.arrival(*select, forward).plus(step))
            }),
        }
    }

    fn combine(&self, cell: CellId, phase: usize, forward: &mut Forward) -> Arrival {
        let table = &self.graph.phases;
        let mut entries = [(START, 0 as ConnId); 4];
        let mut count = 0;
        for &(port, conn) in &self.graph.inputs[cell] {
            if matches!(port, Port::Lut(_)) && self.graph.timed[conn] && table.to_out[conn][phase] {
                entries[count] = (self.arrival(conn, forward).plus(self.delay[conn].to_out as i64), conn);
                count += 1;
            }
        }
        let used = &mut entries[..count];
        if self.pins == Pins::Estimated {
            used.sort_unstable_by(|a, b| b.0.at.cmp(&a.0.at));
            for (rank, entry) in used.iter_mut().enumerate() {
                forward.penalty[entry.1] = RANK_PENALTY[rank];
                entry.0 = entry.0.plus(RANK_PENALTY[rank]);
            }
        }
        let mut latest = used.iter().fold(START, |latest, entry| latest.later(entry.0));
        if let Some(Carry::From(previous)) = self.netlist.logic(cell).map(|l| l.carry) {
            if table.carry_to_out[cell][phase] {
                latest = latest.later(forward.carry[previous].plus(self.carry_to_out[cell]));
            }
        }
        latest
    }

    fn forward(&self, phase: usize, period: i64) -> Forward {
        let cells = self.netlist.cells.len();
        let table = &self.graph.phases;
        let mut forward =
            Forward { out: vec![START; cells], carry: vec![START; cells], data: vec![START; cells], penalty: vec![0; self.graph.connections.len()] };
        for cell in 0..cells {
            if self.netlist.logic(cell).is_some_and(|l| l.ff) {
                let cycles = table.age[cell][phase] as i64;
                forward.out[cell] = Arrival { at: CLOCK_TO_OUT as i64 + self.clock[cell] - cycles * period, cycles };
            }
        }
        for node in &self.graph.order {
            match *node {
                Node::Output(cell) => {
                    if self.netlist.logic(cell).is_some_and(|l| !l.ff) {
                        forward.out[cell] = self.combine(cell, phase, &mut forward);
                    }
                }
                Node::CarryOut(cell) => {
                    let Some(logic) = self.netlist.logic(cell).filter(|l| l.carry != Carry::None) else { continue };
                    let mut latest = START;
                    if let Carry::From(previous) = logic.carry {
                        if table.carry_to_carry[cell][phase] {
                            latest = forward.carry[previous].plus(self.carry_to_carry[cell]);
                        }
                    }
                    for &(port, conn) in &self.graph.inputs[cell] {
                        if is_operand(port) && self.graph.timed[conn] && table.to_carry[conn][phase] {
                            let step = self.delay[conn].to_carry as i64;
                            latest = latest.later(self.into_carry(conn, &forward).plus(step));
                        }
                    }
                    forward.carry[cell] = latest;
                }
            }
        }
        for cell in 0..cells {
            if self.netlist.logic(cell).is_some_and(|l| l.ff) && table.captures[cell][phase] {
                forward.data[cell] = self.combine(cell, phase, &mut forward).plus(CAPTURE_EXTRA as i64 - self.clock[cell]);
            }
        }
        forward
    }

    fn ends(&self, phase: usize, forward: &Forward, visit: &mut dyn FnMut(End)) {
        for cell in 0..self.netlist.cells.len() {
            if forward.data[cell].at > EARLY / 2 {
                visit(End { arrival: forward.data[cell], phase, cell, conn: None });
            }
            for &(port, conn) in &self.graph.inputs[cell] {
                if !matches!(port, Port::Lut(_)) && self.graph.timed[conn] {
                    let arrival = self.arrival(conn, forward).plus(self.delay[conn].to_out as i64 - self.clock[cell]);
                    if arrival.at > EARLY / 2 {
                        visit(End { arrival, phase, cell, conn: Some(conn) });
                    }
                }
            }
        }
    }

    fn backward(&self, phase: usize, forward: &Forward, period: i64, slack: &mut [i64]) {
        let cells = self.netlist.cells.len();
        let table = &self.graph.phases;
        let mut out_required = vec![FAR; cells];
        let mut carry_required = vec![FAR; cells];
        let relax = |conn: ConnId, required: i64, out_required: &mut [i64], slack: &mut [i64]| {
            let Some((driver, _)) = self.graph.drivers[conn] else { return };
            slack[conn] = slack[conn].min(required - self.arrival(conn, forward).at);
            out_required[driver] = out_required[driver].min(required);
        };
        let through = |cell: CellId, required: i64, out_required: &mut [i64], carry_required: &mut [i64], slack: &mut [i64]| {
            for &(port, conn) in &self.graph.inputs[cell] {
                if matches!(port, Port::Lut(_)) && self.graph.timed[conn] && table.to_out[conn][phase] {
                    relax(conn, required - self.delay[conn].to_out as i64 - forward.penalty[conn], out_required, slack);
                }
            }
            if let Some(Carry::From(previous)) = self.netlist.logic(cell).map(|l| l.carry) {
                if table.carry_to_out[cell][phase] {
                    carry_required[previous] = carry_required[previous].min(required - self.carry_to_out[cell]);
                }
            }
        };
        for cell in 0..cells {
            for &(port, conn) in &self.graph.inputs[cell] {
                if !matches!(port, Port::Lut(_)) && self.graph.timed[conn] {
                    relax(conn, period - self.delay[conn].to_out as i64 + self.clock[cell], &mut out_required, slack);
                }
            }
            if self.netlist.logic(cell).is_some_and(|l| l.ff) && table.captures[cell][phase] {
                through(cell, period - CAPTURE_EXTRA as i64 + self.clock[cell], &mut out_required, &mut carry_required, slack);
            }
        }
        for node in self.graph.order.iter().rev() {
            match *node {
                Node::Output(cell) => {
                    if self.netlist.logic(cell).is_some_and(|l| !l.ff) && out_required[cell] < FAR {
                        through(cell, out_required[cell], &mut out_required, &mut carry_required, slack);
                    }
                }
                Node::CarryOut(cell) => {
                    let Some(logic) = self.netlist.logic(cell).filter(|l| l.carry != Carry::None) else { continue };
                    let required = carry_required[cell];
                    if required == FAR {
                        continue;
                    }
                    for &(port, conn) in &self.graph.inputs[cell] {
                        if !is_operand(port) || !self.graph.timed[conn] || !table.to_carry[conn][phase] {
                            continue;
                        }
                        let before = required - self.delay[conn].to_carry as i64;
                        match &self.graph.gates[conn] {
                            None => relax(conn, before, &mut out_required, slack),
                            Some(gate) => {
                                for select in &gate.selects {
                                    let at = before - self.delay[*select].to_out as i64 - forward.penalty[*select];
                                    relax(*select, at, &mut out_required, slack);
                                    slack[conn] = slack[conn].min(at - self.arrival(*select, forward).at);
                                }
                            }
                        }
                    }
                    if let Carry::From(previous) = logic.carry {
                        if table.carry_to_carry[cell][phase] {
                            carry_required[previous] =
                                carry_required[previous].min(required - self.carry_to_carry[cell]);
                        }
                    }
                }
            }
        }
    }

    fn worst_paths(&self, forwards: &[Forward], count: usize) -> Vec<Path> {
        let mut ends: Vec<End> = Vec::new();
        for (phase, forward) in forwards.iter().enumerate() {
            self.ends(phase, forward, &mut |end| ends.push(end));
        }
        ends.sort_unstable_by_key(|end| -end.arrival.at);
        let mut groups = std::collections::HashSet::new();
        ends.retain(|end| {
            let net = match end.conn {
                Some(conn) => self.graph.connections[conn].net,
                None => self.netlist.logic(end.cell).and_then(|l| l.output).expect("registered cell with an output"),
            };
            groups.insert((end.conn.is_some(), self.netlist.nets[net].name.split('[').next().expect("net name").to_string()))
        });
        ends.truncate(count);
        ends.iter().map(|end| self.trace(&forwards[end.phase], end)).collect()
    }

    fn trace(&self, forward: &Forward, end: &End) -> Path {
        let mut steps = vec![Step { cell: end.cell, at: Some(end.arrival.at) }];
        let mut node = match end.conn {
            Some(conn) => Some(Node::Output(self.graph.drivers[conn].expect("driven net").0)),
            None => self.predecessor(end.cell, end.arrival.at - CAPTURE_EXTRA as i64 + self.clock[end.cell], end.phase, false, forward),
        };
        while let Some(current) = node {
            let (cell, is_carry) = match current {
                Node::Output(cell) => (cell, false),
                Node::CarryOut(cell) => (cell, true),
            };
            let at = if is_carry { forward.carry[cell].at } else { forward.out[cell].at };
            steps.push(Step { cell, at: (at > EARLY / 2).then_some(at) });
            let start = self.netlist.logic(cell).is_none_or(|l| l.ff && !is_carry);
            node = if start { None } else { self.predecessor(cell, at, end.phase, is_carry, forward) };
        }
        steps.reverse();
        Path { phase: end.phase, steps }
    }

    fn predecessor(&self, cell: CellId, at: i64, phase: usize, is_carry: bool, forward: &Forward) -> Option<Node> {
        let logic = self.netlist.logic(cell)?;
        if let Carry::From(previous) = logic.carry {
            let step = if is_carry { self.carry_to_carry[cell] } else { self.carry_to_out[cell] };
            if forward.carry[previous].at + step == at {
                return Some(Node::CarryOut(previous));
            }
        }
        self.graph.inputs[cell].iter().filter(|(port, conn)| matches!(port, Port::Lut(_)) && self.graph.timed[*conn]).find_map(
            |(_, conn)| {
                let (driver, _) = self.graph.drivers[*conn]?;
                if is_carry {
                    let gated = self.graph.gates[*conn].as_ref().map_or(driver, |gate| gate.cell);
                    let start = self.into_carry(*conn, forward).at;
                    (start + self.delay[*conn].to_carry as i64 == at).then_some(Node::Output(gated))
                } else {
                    let relevant = self.graph.phases.to_out[*conn][phase];
                    let step = self.delay[*conn].to_out as i64 + forward.penalty[*conn];
                    (relevant && self.arrival(*conn, forward).at + step == at).then_some(Node::Output(driver))
                }
            },
        )
    }
}
