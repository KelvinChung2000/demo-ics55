use crate::netlist::{Carry, CellId, Control, Logic, NetId, Netlist, Port};
use crate::timing::{Connection, Node};

pub const PHASES: usize = if cfg!(feature = "single_phase") { 1 } else { 4 };
const PHASE_REGISTERS: usize = if PHASES == 1 { 0 } else { PHASES };
pub const NEVER: u8 = 8;

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Level {
    Low,
    High,
    Unknown,
}

pub struct PhaseTable {
    pub age: Vec<[u8; PHASES]>,
    pub captures: Vec<[bool; PHASES]>,
    pub to_out: Vec<[bool; PHASES]>,
    pub to_carry: Vec<[bool; PHASES]>,
    pub carry_to_out: Vec<[bool; PHASES]>,
    pub carry_to_carry: Vec<[bool; PHASES]>,
}

fn known(level: bool) -> Level {
    if level {
        Level::High
    } else {
        Level::Low
    }
}

fn join(a: Level, b: Level) -> Level {
    if a == b {
        a
    } else {
        Level::Unknown
    }
}

const MAJORITY: u16 = 0b1110_1000_1110_1000;

fn evaluate(table: u16, inputs: [Level; 4]) -> Level {
    let mut seen: Option<Level> = None;
    for index in 0..16u16 {
        let possible = (0..4).all(|k| inputs[k] == Level::Unknown || (inputs[k] == Level::High) == (index >> k & 1 == 1));
        if possible {
            let value = known(table >> index & 1 == 1);
            seen = Some(seen.map_or(value, |s| join(s, value)));
        }
    }
    seen.expect("at least one table entry is possible")
}

fn matters(table: u16, inputs: [Level; 4], pin: usize) -> bool {
    if inputs[pin] != Level::Unknown {
        return true;
    }
    (0..16u16).any(|index| {
        let possible = (0..4).all(|k| inputs[k] == Level::Unknown || (inputs[k] == Level::High) == (index >> k & 1 == 1));
        possible && (table >> index & 1) != (table >> (index ^ (1 << pin)) & 1)
    })
}

fn holds(logic: &Logic, inputs: [Level; 4]) -> bool {
    let own = (0..4).find(|k| logic.inputs[*k].is_some() && logic.inputs[*k] == logic.output);
    own.is_some_and(|own| {
        (0..16u16).all(|index| {
            let possible = (0..4).all(|k| inputs[k] == Level::Unknown || (inputs[k] == Level::High) == (index >> k & 1 == 1));
            !possible || (logic.init >> index & 1) == (index >> own & 1)
        })
    })
}

struct Simulation<'a> {
    netlist: &'a Netlist,
    order: &'a [Node],
    state: Vec<[Level; PHASES]>,
}

struct Snapshot {
    out: Vec<Level>,
    carry: Vec<Level>,
}

impl Simulation<'_> {
    fn net(&self, net: Option<NetId>, out: &[Level]) -> Level {
        let Some(net) = net else { return Level::Low };
        if net == self.netlist.reset {
            return Level::Low;
        }
        match self.netlist.nets[net].driver {
            Some((cell, _)) => out[cell],
            None => Level::Unknown,
        }
    }

    fn inputs(&self, cell: CellId, snapshot: &Snapshot) -> [Level; 4] {
        let logic = self.netlist.logic(cell).expect("logic cell");
        let mut inputs = logic.inputs.map(|net| self.net(net, &snapshot.out));
        if logic.carry != Carry::None {
            inputs[0] = match logic.carry {
                Carry::From(previous) => snapshot.carry[previous],
                _ => Level::Unknown,
            };
        }
        inputs
    }

    fn snapshot(&self, phase: usize) -> Snapshot {
        let cells = self.netlist.cells.len();
        let mut snapshot = Snapshot { out: vec![Level::Unknown; cells], carry: vec![Level::Unknown; cells] };
        for cell in 0..cells {
            if self.netlist.logic(cell).is_some_and(|l| l.ff) {
                snapshot.out[cell] = self.state[cell][phase];
            }
        }
        for node in self.order {
            match *node {
                Node::Output(cell) => {
                    if let Some(logic) = self.netlist.logic(cell).filter(|l| !l.ff) {
                        snapshot.out[cell] = evaluate(logic.init, self.inputs(cell, &snapshot));
                    }
                }
                Node::CarryOut(cell) => {
                    if self.netlist.logic(cell).is_some_and(|l| l.carry != Carry::None) {
                        snapshot.carry[cell] = evaluate(MAJORITY, self.inputs(cell, &snapshot));
                    }
                }
            }
        }
        snapshot
    }

    fn control(&self, control: Control, snapshot: &Snapshot) -> Level {
        match control {
            Control::Always => Level::High,
            Control::Never => Level::Low,
            Control::Net(net) => self.net(Some(net), &snapshot.out),
        }
    }
}

pub fn analyse(netlist: &Netlist, order: &[Node], connections: &[Connection], masking: bool) -> PhaseTable {
    let cells = netlist.cells.len();
    let phase_of = |cell: CellId| -> Option<usize> {
        let logic = netlist.logic(cell).filter(|l| l.ff)?;
        let name = &netlist.nets[logic.output?].name;
        (0..PHASES).find(|p| *name == format!("core_i.p{p}"))
    };
    let phase_cells: Vec<Option<usize>> = (0..cells).map(phase_of).collect();
    assert_eq!(phase_cells.iter().flatten().count(), PHASE_REGISTERS, "the netlist must keep one register core_i.p<phase> per phase, or none in a single_phase build");
    let mut simulation = Simulation { netlist, order, state: vec![[Level::Unknown; PHASES]; cells] };
    for (cell, phase) in phase_cells.iter().enumerate() {
        if let Some(phase) = phase {
            simulation.state[cell] = std::array::from_fn(|p| known(p == *phase));
        }
    }
    let mut snapshots: Vec<Snapshot>;
    loop {
        snapshots = (0..PHASES).map(|phase| simulation.snapshot(phase)).collect();
        let mut changed = false;
        for cell in (0..cells).filter(|c| phase_cells[*c].is_none()) {
            let Some(logic) = netlist.logic(cell).filter(|l| l.ff) else { continue };
            for phase in 0..PHASES {
                let snapshot = &snapshots[phase];
                let held = simulation.state[cell][phase];
                let data = evaluate(logic.init, simulation.inputs(cell, snapshot));
                let loaded = match simulation.control(logic.enable, snapshot) {
                    Level::High => data,
                    Level::Low => held,
                    Level::Unknown => join(data, held),
                };
                let next = match simulation.control(logic.reset, snapshot) {
                    Level::High => known(logic.set),
                    Level::Low => loaded,
                    Level::Unknown => join(known(logic.set), loaded),
                };
                let slot = &mut simulation.state[cell][(phase + 1) % PHASES];
                if *slot == Level::Unknown && next != Level::Unknown {
                    *slot = next;
                    changed = true;
                }
            }
        }
        if !changed {
            break;
        }
    }
    let mut table = PhaseTable {
        age: vec![[0; PHASES]; cells],
        captures: vec![[true; PHASES]; cells],
        to_out: vec![[true; PHASES]; connections.len()],
        to_carry: vec![[true; PHASES]; connections.len()],
        carry_to_out: vec![[true; PHASES]; cells],
        carry_to_carry: vec![[true; PHASES]; cells],
    };
    for cell in 0..cells {
        let Some(logic) = netlist.logic(cell) else { continue };
        if !logic.ff {
            continue;
        }
        let mut changes = [true; PHASES];
        for phase in 0..PHASES {
            let snapshot = &snapshots[phase];
            let enable = simulation.control(logic.enable, snapshot);
            let reset = simulation.control(logic.reset, snapshot);
            let (now, next) = (simulation.state[cell][phase], simulation.state[cell][(phase + 1) % PHASES]);
            let still = (now == next && now != Level::Unknown)
                || (reset == Level::Low && holds(logic, simulation.inputs(cell, snapshot)));
            changes[phase] = (enable != Level::Low || reset != Level::Low) && !still;
            table.captures[cell][phase] = enable != Level::Low && reset != Level::High;
        }
        for phase in 0..PHASES {
            table.age[cell][phase] =
                (0..PHASES).find(|back| changes[(phase + 2 * PHASES - 1 - back) % PHASES]).map_or(NEVER, |back| back as u8);
        }
    }
    if masking {
        for (conn, connection) in connections.iter().enumerate() {
            let sink = netlist.nets[connection.net].sinks[connection.sink];
            let (Port::Lut(pin), Some(logic)) = (sink.port, netlist.logic(sink.cell)) else { continue };
            for phase in 0..PHASES {
                let inputs = simulation.inputs(sink.cell, &snapshots[phase]);
                table.to_out[conn][phase] = matters(logic.init, inputs, pin as usize);
                table.to_carry[conn][phase] = matters(MAJORITY, inputs, pin as usize);
            }
        }
        for cell in 0..cells {
            let Some(logic) = netlist.logic(cell) else { continue };
            for phase in 0..PHASES {
                let inputs = simulation.inputs(cell, &snapshots[phase]);
                table.carry_to_out[cell][phase] = matters(logic.init, inputs, 0);
                table.carry_to_carry[cell][phase] = matters(MAJORITY, inputs, 0);
            }
        }
    }
    table
}

pub fn summary(netlist: &Netlist, table: &PhaseTable) -> String {
    let mut lines = Vec::new();
    for cell in 0..netlist.cells.len() {
        let Some(net) = netlist.logic(cell).filter(|l| l.ff).and_then(|l| l.output) else { continue };
        lines.push(format!("{:?} {:?} {}", table.age[cell], table.captures[cell].map(u8::from), netlist.nets[net].name));
    }
    lines.sort();
    lines.join("\n")
}

