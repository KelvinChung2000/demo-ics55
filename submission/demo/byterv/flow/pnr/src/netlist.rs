use std::collections::HashMap;
use std::fs;
use std::path::Path;

pub type NetId = usize;
pub type CellId = usize;

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Control {
    Always,
    Never,
    Net(NetId),
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Carry {
    None,
    Seed,
    From(CellId),
}

#[derive(Clone, Debug)]
pub struct Logic {
    pub init: u16,
    pub ff: bool,
    pub set: bool,
    pub output: Option<NetId>,
    pub enable: Control,
    pub reset: Control,
    pub carry: Carry,
    pub inputs: [Option<NetId>; 4],
}

#[derive(Clone, Debug)]
pub struct Block {
    pub flags: Vec<String>,
    pub inputs: Vec<(String, NetId)>,
    pub ties: Vec<(String, bool)>,
    pub outputs: Vec<(String, NetId)>,
}

#[derive(Clone, Debug)]
pub enum Kind {
    Logic(Logic),
    Macc(Block),
    Pad(Block),
    Buffer(NetId),
}

#[derive(Clone, Debug)]
pub struct Cell {
    pub name: String,
    pub kind: Kind,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug, Hash)]
pub enum Port {
    Lut(u8),
    Enable,
    Reset,
    Block(u8),
}

#[derive(Clone, Copy, Debug)]
pub struct Sink {
    pub cell: CellId,
    pub port: Port,
}

pub struct Net {
    pub name: String,
    pub driver: Option<(CellId, u8)>,
    pub sinks: Vec<Sink>,
}

pub struct Netlist {
    pub cells: Vec<Cell>,
    pub nets: Vec<Net>,
    pub reset: NetId,
    pub chains: Vec<Vec<CellId>>,
    pub gated: HashMap<CellId, Vec<NetId>>,
}

struct Interner {
    ids: HashMap<String, NetId>,
    names: Vec<String>,
}

impl Interner {
    fn get(&mut self, key: &str) -> NetId {
        *self.ids.entry(key.to_string()).or_insert_with(|| {
            self.names.push(key.to_string());
            self.names.len() - 1
        })
    }
    fn optional(&mut self, key: &str) -> Option<NetId> {
        (key != "-").then(|| self.get(key))
    }
    fn control(&mut self, key: &str) -> Control {
        match key {
            "1" => Control::Always,
            "0" => Control::Never,
            _ => Control::Net(self.get(key)),
        }
    }
}

fn block(fields: &[&str], nets: &mut Interner, outputs: &str) -> Block {
    let flags = if fields[0] == "-" { vec![] } else { fields[0].split(',').map(String::from).collect() };
    let mut result = Block { flags, inputs: vec![], ties: vec![], outputs: vec![] };
    for field in &fields[1..] {
        let (pin, net) = field.split_once('=').expect("pin=net");
        match net {
            "-" => {}
            "0" | "1" => result.ties.push((pin.to_string(), net == "1")),
            _ if pin.starts_with(outputs) => result.outputs.push((pin.to_string(), nets.get(net))),
            _ => result.inputs.push((pin.to_string(), nets.get(net))),
        }
    }
    result
}

impl Netlist {
    pub fn load(path: &Path) -> Netlist {
        let text = fs::read_to_string(path).unwrap_or_else(|e| panic!("{}: {e}", path.display()));
        let mut interner = Interner { ids: HashMap::new(), names: vec![] };
        let mut cells = Vec::new();
        let mut carries = Vec::new();
        let (mut clock, mut reset) = (None, None);
        let mut labels = HashMap::new();
        let mut gates: Vec<(String, Vec<NetId>)> = Vec::new();
        for line in text.lines() {
            let f: Vec<&str> = line.split_whitespace().collect();
            match f[0] {
                "lc" => {
                    let logic = Logic {
                        init: u16::from_str_radix(f[2], 16).expect("INIT"),
                        ff: f[3] == "1",
                        set: f[4] == "1",
                        output: interner.optional(f[5]),
                        enable: interner.control(f[6]),
                        reset: interner.control(f[7]),
                        carry: Carry::None,
                        inputs: [9, 10, 11, 12].map(|i| interner.optional(f[i])),
                    };
                    carries.push((cells.len(), f[8].to_string()));
                    cells.push(Cell { name: f[1].to_string(), kind: Kind::Logic(logic) });
                }
                "macc" => cells.push(Cell { name: f[1].into(), kind: Kind::Macc(block(&f[2..], &mut interner, "Q")) }),
                "io" => cells.push(Cell { name: f[1].into(), kind: Kind::Pad(block(&f[2..], &mut interner, "OUT")) }),
                "global" => {
                    let net = interner.get(f[1]);
                    cells.push(Cell { name: format!("global.{}", f[1]), kind: Kind::Buffer(net) });
                }
                "gated" => gates.push((f[1].to_string(), f[2..].iter().map(|net| interner.get(net)).collect())),
                "clock" => clock = Some(interner.get(f[1])),
                "reset" => reset = Some(interner.get(f[1])),
                "net" => {
                    labels.insert(f[1].to_string(), f[2].to_string());
                }
                other => panic!("unknown netlist record {other}"),
            }
        }
        let by_name: HashMap<String, CellId> = cells.iter().enumerate().map(|(i, c)| (c.name.clone(), i)).collect();
        let gated = gates.into_iter().map(|(name, selects)| (by_name[&name], selects)).collect();
        let mut next = HashMap::new();
        let mut seeds = Vec::new();
        for (cell, text) in carries {
            let carry = match text.as_str() {
                "-" => Carry::None,
                "seed" => {
                    seeds.push(cell);
                    Carry::Seed
                }
                name => {
                    next.insert(by_name[name], cell);
                    Carry::From(by_name[name])
                }
            };
            if let Kind::Logic(logic) = &mut cells[cell].kind {
                logic.carry = carry;
            }
        }
        let chains = seeds
            .into_iter()
            .map(|seed| std::iter::successors(Some(seed), |cell| next.get(cell).copied()).collect())
            .collect();
        let global: Vec<NetId> = cells.iter().filter_map(|c| if let Kind::Buffer(net) = c.kind { Some(net) } else { None }).collect();
        let mut nets: Vec<Net> = interner
            .names
            .iter()
            .map(|key| Net { name: labels.get(key).unwrap_or(key).clone(), driver: None, sinks: vec![] })
            .collect();
        for (id, cell) in cells.iter().enumerate() {
            match &cell.kind {
                Kind::Logic(logic) => {
                    if let Some(net) = logic.output {
                        nets[net].driver = Some((id, 0));
                    }
                    for (pin, net) in logic.inputs.iter().enumerate() {
                        if let Some(net) = net {
                            nets[*net].sinks.push(Sink { cell: id, port: Port::Lut(pin as u8) });
                        }
                    }
                    for (control, port) in [(logic.enable, Port::Enable), (logic.reset, Port::Reset)] {
                        if let (Control::Net(net), false) = (control, port == Port::Enable && matches!(control, Control::Net(n) if global.contains(&n))) {
                            nets[net].sinks.push(Sink { cell: id, port });
                        }
                    }
                }
                Kind::Buffer(net) => nets[*net].sinks.push(Sink { cell: id, port: Port::Block(0) }),
                Kind::Macc(block) | Kind::Pad(block) => {
                    for (pin, (_, net)) in block.outputs.iter().enumerate() {
                        nets[*net].driver = Some((id, pin as u8));
                    }
                    for (pin, (_, net)) in block.inputs.iter().enumerate() {
                        nets[*net].sinks.push(Sink { cell: id, port: Port::Block(pin as u8) });
                    }
                }
            }
        }
        let (clock, reset) = (clock.expect("clock record"), reset.expect("reset record"));
        for (id, net) in nets.iter().enumerate() {
            assert!(net.driver.is_some() || net.sinks.is_empty() || id == clock || id == reset, "net {} has no driver", net.name);
        }
        Netlist { cells, nets, reset, chains, gated }
    }

    pub fn logic(&self, cell: CellId) -> Option<&Logic> {
        match &self.cells[cell].kind {
            Kind::Logic(logic) => Some(logic),
            _ => None,
        }
    }

    pub fn driven(&self, cell: CellId) -> Vec<NetId> {
        match &self.cells[cell].kind {
            Kind::Logic(logic) => logic.output.into_iter().collect(),
            Kind::Buffer(_) => vec![],
            Kind::Macc(block) | Kind::Pad(block) => block.outputs.iter().map(|(_, net)| *net).collect(),
        }
    }
}
