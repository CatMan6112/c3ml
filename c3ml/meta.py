import collections, pathlib, struct, sys


# reads .NET metadata out of a dll without running it. stdlib only.
# enough of ECMA-335 to see what a mod is, what it needs and what it pokes at in the game. nested
# type names come out as Ns.Outer+Inner which is how harmony and typeof write them too.


class BadImage(Exception):
    """not a .NET dll or too broken to read"""


# table ids
MODULE, TYPEREF, TYPEDEF, FIELDPTR, FIELD, METHODPTR, METHOD, PARAMPTR, PARAM = range(9)
MEMBERREF, CUSTOMATTR = 0x0A, 0x0C
MODULEREF, TYPESPEC, ASSEMBLY, ASSEMBLYREF, NESTEDCLASS = 0x1A, 0x1B, 0x20, 0x23, 0x29

S, G, B = "s", "g", "b"  # string/guid/blob heap columns


def T(t):
    return ("t", t)


def C(name):
    return ("c", name)


# bits used by the tag and which table each tag means
CODED = {
    "TypeDefOrRef": (2, [TYPEDEF, TYPEREF, TYPESPEC]),
    "HasConstant": (2, [FIELD, PARAM, 0x17]),
    "HasCustomAttribute": (5, [METHOD, FIELD, TYPEREF, TYPEDEF, PARAM, 0x09, MEMBERREF, MODULE, 0x0E, 0x17,
                               0x14, 0x11, MODULEREF, TYPESPEC, ASSEMBLY, ASSEMBLYREF, 0x26, 0x27, 0x28,
                               0x2A, 0x2C, 0x2B]),
    "HasFieldMarshal": (1, [FIELD, PARAM]),
    "HasDeclSecurity": (2, [TYPEDEF, METHOD, ASSEMBLY]),
    "MemberRefParent": (3, [TYPEDEF, TYPEREF, MODULEREF, METHOD, TYPESPEC]),
    "HasSemantics": (1, [0x14, 0x17]),
    "MethodDefOrRef": (1, [METHOD, MEMBERREF]),
    "MemberForwarded": (1, [FIELD, METHOD]),
    "Implementation": (2, [0x26, ASSEMBLYREF, 0x27]),
    "CustomAttributeType": (3, [None, None, METHOD, MEMBERREF, None]),
    "ResolutionScope": (2, [MODULE, MODULEREF, ASSEMBLYREF, TYPEREF]),
    "TypeOrMethodDef": (1, [TYPEDEF, METHOD]),
}

# every table has to be listed even unused ones. rows are packed back to back so
# one missing table throws off everything after it
TABLES = {
    0x00: [2, S, G, G, G],
    0x01: [C("ResolutionScope"), S, S],
    0x02: [4, S, S, C("TypeDefOrRef"), T(FIELD), T(METHOD)],
    0x03: [T(FIELD)],
    0x04: [2, S, B],
    0x05: [T(METHOD)],
    0x06: [4, 2, 2, S, B, T(PARAM)],
    0x07: [T(PARAM)],
    0x08: [2, 2, S],
    0x09: [T(TYPEDEF), C("TypeDefOrRef")],
    0x0A: [C("MemberRefParent"), S, B],
    0x0B: [1, 1, C("HasConstant"), B],
    0x0C: [C("HasCustomAttribute"), C("CustomAttributeType"), B],
    0x0D: [C("HasFieldMarshal"), B],
    0x0E: [2, C("HasDeclSecurity"), B],
    0x0F: [2, 4, T(TYPEDEF)],
    0x10: [4, T(FIELD)],
    0x11: [B],
    0x12: [T(TYPEDEF), T(0x14)],
    0x13: [T(0x14)],
    0x14: [2, S, C("TypeDefOrRef")],
    0x15: [T(TYPEDEF), T(0x17)],
    0x16: [T(0x17)],
    0x17: [2, S, B],
    0x18: [2, T(METHOD), C("HasSemantics")],
    0x19: [T(TYPEDEF), C("MethodDefOrRef"), C("MethodDefOrRef")],
    0x1A: [S],
    0x1B: [B],
    0x1C: [2, C("MemberForwarded"), S, T(MODULEREF)],
    0x1D: [4, T(FIELD)],
    0x1E: [4, 4],
    0x1F: [4],
    0x20: [4, 2, 2, 2, 2, 4, B, S, S],
    0x21: [4],
    0x22: [4, 4, 4],
    0x23: [2, 2, 2, 2, 4, B, S, S, B],
    0x24: [4, T(ASSEMBLYREF)],
    0x25: [4, 4, 4, T(ASSEMBLYREF)],
    0x26: [4, S, B],
    0x27: [4, 4, S, S, C("Implementation")],
    0x28: [4, 4, S, C("Implementation")],
    0x29: [T(TYPEDEF), T(TYPEDEF)],
    0x2A: [2, 2, C("TypeOrMethodDef"), S],
    0x2B: [C("MethodDefOrRef"), B],
    0x2C: [T(0x2A), C("TypeDefOrRef")],
}

PRIM = {
    0x01: "System.Void", 0x02: "System.Boolean", 0x03: "System.Char", 0x04: "System.SByte",
    0x05: "System.Byte", 0x06: "System.Int16", 0x07: "System.UInt16", 0x08: "System.Int32",
    0x09: "System.UInt32", 0x0A: "System.Int64", 0x0B: "System.UInt64", 0x0C: "System.Single",
    0x0D: "System.Double", 0x0E: "System.String", 0x16: "System.TypedReference", 0x18: "System.IntPtr",
    0x19: "System.UIntPtr", 0x1C: "System.Object",
}

FIXED = {
    "System.Boolean": "?", "System.Char": "H", "System.SByte": "b", "System.Byte": "B",
    "System.Int16": "h", "System.UInt16": "H", "System.Int32": "i", "System.UInt32": "I",
    "System.Int64": "q", "System.UInt64": "Q", "System.Single": "f", "System.Double": "d",
}

METHOD_TYPES = {0: "Normal", 1: "Getter", 2: "Setter", 3: "Constructor", 4: "StaticConstructor",
                5: "Enumerator", 6: "Async"}
HOOKS = ("Prefix", "Postfix", "Transpiler", "Finalizer", "ILManipulator")

Type = collections.namedtuple("Type", "full base base_asm methods fields")
Method = collections.namedtuple("Method", "name params ret static generic")
Field = collections.namedtuple("Field", "name type static")
# asm is the assembly the owner type lives in. params is None for fields or when the sig was junk
MemberRef = collections.namedtuple("MemberRef", "owner asm name kind params ret")
# target is type or method or assembly or other. on is the type it sits on and member is the method name
Attr = collections.namedtuple("Attr", "type target on member args named")


def type_name(aqn):
    """Ns.Type out of Ns.Type, Assembly-CSharp, Version=0.0.0.0 and so on. generic args come out
    as List`1<System.String> so they match how signatures read"""
    if aqn is None:
        return None
    return _reflection_name(aqn.strip(), 0)[0]


def type_asm(aqn):
    """the assembly part of a type name or None. typeof only writes it for other assemblies"""
    if not aqn:
        return None
    _, j = _reflection_name(aqn.strip(), 0)
    rest = aqn.strip()[j:].lstrip(", ")
    return rest.split(",", 1)[0].strip() or None


def _reflection_name(s, i):
    # (name, index after it). stops at the comma before the assembly or at a closing bracket
    j = i
    while j < len(s) and s[j] not in "[],":
        j += 1
    name = s[i:j].strip()
    while j < len(s) and s[j] == "[":
        if j + 1 < len(s) and s[j + 1] in "],*":
            k = s.index("]", j)  # array like [] or [,]
            name += s[j:k + 1]
            j = k + 1
            continue
        args, j = [], j + 1
        while j < len(s) and s[j] != "]":
            if s[j] == "[":
                # assembly qualified arg. skip its assembly part to the bracket that closes it
                a, j = _reflection_name(s, j + 1)
                j = s.index("]", j) + 1
            else:
                a, j = _reflection_name(s, j)
            args.append(a)
            if j < len(s) and s[j] == ",":
                j += 1
        name += "<" + ",".join(args) + ">"
        j += 1
    while j < len(s) and s[j] in "&*":
        name += s[j]
        j += 1
    return name, j


def patched_method(p):
    """the real method name a patch from patches() lands on, or None when it doesnt say"""
    kind, name = p.get("method_type"), p.get("method")
    if kind == "Getter":
        return "get_" + name if name else None
    if kind == "Setter":
        return "set_" + name if name else None
    if kind == "Constructor":
        return ".ctor"
    if kind == "StaticConstructor":
        return ".cctor"
    # Enumerator and Async patch MoveNext on a compiler made class but the named method still has to exist
    return name


def open_head(name):
    # Singleton`1<PlayerCamera> is looked up as Singleton`1
    return name.split("<", 1)[0] if name else name


class _Reader:
    def __init__(self, data, pos=0):
        self.d, self.p = data, pos

    def u8(self):
        v = self.d[self.p]
        self.p += 1
        return v

    def cu(self):
        """compressed unsigned int. 1 or 2 or 4 bytes big endian"""
        d, p = self.d, self.p
        b = d[p]
        if b < 0x80:
            self.p += 1
            return b
        if b < 0xC0:
            self.p += 2
            return (b & 0x3F) << 8 | d[p + 1]
        self.p += 4
        return (b & 0x1F) << 24 | d[p + 1] << 16 | d[p + 2] << 8 | d[p + 3]

    def fixed(self, fmt):
        v = struct.unpack_from("<" + fmt, self.d, self.p)[0]
        self.p += struct.calcsize(fmt)
        return v

    def ser_string(self):
        if self.d[self.p] == 0xFF:
            self.p += 1
            return None
        n = self.cu()
        if self.p + n > len(self.d):
            raise ValueError("string runs off the end")
        v = bytes(self.d[self.p:self.p + n]).decode("utf-8", "replace")
        self.p += n
        return v


class Dll:
    @classmethod
    def open(cls, path):
        return cls(pathlib.Path(path).read_bytes())

    def __init__(self, data):
        self.data = bytes(data)
        self._strs, self._patches = {}, None
        try:
            self._read_pe()
            self._read_tables()
            self._build()
        except (struct.error, IndexError, ValueError, KeyError, RecursionError) as e:
            raise BadImage(f"cant read the metadata ({type(e).__name__}: {e})") from None

    # raw layout

    def _read_pe(self):
        d = self.data
        if d[:2] != b"MZ":
            raise BadImage("not a PE file")
        pe = struct.unpack_from("<I", d, 0x3C)[0]
        if d[pe:pe + 4] != b"PE\0\0":
            raise BadImage("not a PE file")
        nsec, optsize = struct.unpack_from("<H", d, pe + 6)[0], struct.unpack_from("<H", d, pe + 20)[0]
        opt = pe + 24
        magic = struct.unpack_from("<H", d, opt)[0]
        if magic not in (0x10B, 0x20B):
            raise BadImage("weird optional header")
        dirs = opt + (96 if magic == 0x10B else 112)
        if struct.unpack_from("<I", d, dirs - 4)[0] < 15:
            raise BadImage("no CLI header so its a native dll")
        cli_rva = struct.unpack_from("<I", d, dirs + 14 * 8)[0]
        if not cli_rva:
            raise BadImage("no CLI header so its a native dll")
        self._secs = []
        s = opt + optsize
        for _ in range(nsec):
            vsize, va, rawsize, raw = struct.unpack_from("<IIII", d, s + 8)
            self._secs.append((va, max(vsize, rawsize), raw))
            s += 40
        cli = self._off(cli_rva)
        self._md = self._off(struct.unpack_from("<I", d, cli + 8)[0])

    def _off(self, rva):
        for va, size, raw in self._secs:
            if va <= rva < va + size:
                return rva - va + raw
        raise BadImage(f"rva {rva:#x} isnt in any section")

    def _read_tables(self):
        d, md = self.data, self._md
        if struct.unpack_from("<I", d, md)[0] != 0x424A5342:
            raise BadImage("metadata signature is wrong")
        p = md + 16 + struct.unpack_from("<I", d, md + 12)[0]
        nstreams = struct.unpack_from("<H", d, p + 2)[0]
        p += 4
        streams = {}
        for _ in range(nstreams):
            off, size = struct.unpack_from("<II", d, p)
            p += 8
            end = d.index(b"\0", p)
            name = d[p:end].decode("ascii", "replace")
            p += (end - p + 4) & ~3  # name and its null padded to 4
            streams[name] = (md + off, size)
        self._str = streams.get("#Strings", (0, 0))[0]
        self._blob = streams.get("#Blob", (0, 0))[0]
        self._us = streams.get("#US", (0, 0))
        # #- is the uncompressed kind. obfuscators and edit and continue builds use it
        tbl = streams.get("#~") or streams.get("#-")
        if not tbl:
            raise BadImage("no metadata tables")
        t = tbl[0]
        heap = d[t + 6]
        valid = struct.unpack_from("<Q", d, t + 8)[0]
        p = t + 24
        rows = [0] * 64
        for i in range(64):
            if valid >> i & 1:
                rows[i] = struct.unpack_from("<I", d, p)[0]
                p += 4
        if heap & 0x40:
            p += 4  # extra data some #- streams carry
        heaps = {S: 4 if heap & 1 else 2, G: 4 if heap & 2 else 2, B: 4 if heap & 4 else 2}

        def coded(name):
            bits, tabs = CODED[name]
            big = max(rows[x] for x in tabs if x is not None)
            return 2 if big < 1 << (16 - bits) else 4

        self.rows = rows
        self.tables = {}
        for tid in range(64):
            if not rows[tid]:
                continue
            if tid not in TABLES:
                raise BadImage(f"unknown metadata table {tid:#x}")
            sizes = []
            for c in TABLES[tid]:
                if isinstance(c, int):
                    sizes.append(c)
                elif c in heaps:
                    sizes.append(heaps[c])
                elif c[0] == "t":
                    sizes.append(2 if rows[c[1]] < 65536 else 4)
                else:
                    sizes.append(coded(c[1]))
            fmt = "<" + "".join({1: "B", 2: "H", 4: "I"}[x] for x in sizes)
            n = struct.calcsize(fmt) * rows[tid]
            self.tables[tid] = list(struct.iter_unpack(fmt, d[p:p + n]))
            p += n

    def _s(self, off):
        v = self._strs.get(off)
        if v is None:
            p = self._str + off
            v = self._strs[off] = self.data[p:self.data.index(b"\0", p)].decode("utf-8", "replace")
        return v

    def _b(self, off):
        r = _Reader(self.data, self._blob + off)
        n = r.cu()
        return self.data[r.p:r.p + n]

    def _t(self, tid):
        return self.tables.get(tid, [])

    @staticmethod
    def _coded(name, v):
        bits, tabs = CODED[name]
        return tabs[v & (1 << bits) - 1], v >> bits

    def _span(self, rows, i, col, tid, ptr):
        """1 based indexes into tid that row i owns. goes through the ptr table if there is one"""
        ptrs = self._t(ptr)
        end_all = (len(ptrs) if ptrs else len(self._t(tid))) + 1
        start = rows[i][col]
        end = rows[i + 1][col] if i + 1 < len(rows) else end_all
        idx = range(start, min(end, end_all))
        return [ptrs[x - 1][0] for x in idx] if ptrs else list(idx)

    # names

    def _typedef_name(self, i):
        v = self._tdnames.get(i)
        if v is None:
            row = self._t(TYPEDEF)[i - 1]
            name, ns = self._s(row[1]), self._s(row[2])
            enc = self._enclosing.get(i)
            if enc and enc != i:
                v = self._typedef_name(enc) + "+" + name
            else:
                v = f"{ns}.{name}" if ns else name
            self._tdnames[i] = v
        return v

    def _typeref(self, i):
        """(full name, assembly name or None)"""
        v = self._trnames.get(i)
        if v is None:
            scope, name, ns = self._t(TYPEREF)[i - 1]
            tab, idx = self._coded("ResolutionScope", scope)
            name, ns = self._s(name), self._s(ns)
            if tab == TYPEREF and idx and idx != i:
                outer, asm = self._typeref(idx)
                v = (outer + "+" + name, asm)
            else:
                full = f"{ns}.{name}" if ns else name
                if tab == ASSEMBLYREF and idx:
                    v = (full, self._s(self._t(ASSEMBLYREF)[idx - 1][6]))
                elif tab == MODULE:
                    v = (full, self.name)
                else:
                    v = (full, None)
            self._trnames[i] = v
        return v

    def _tdor(self, tab, idx):
        if tab == TYPEDEF:
            return self._typedef_name(idx), self.name
        if tab == TYPEREF:
            return self._typeref(idx)
        return self._spec(idx)

    def _tdor_token(self, v):
        return self._tdor([TYPEDEF, TYPEREF, TYPESPEC][v & 3], v >> 2)

    def _spec(self, i):
        """a TypeSpec as a name plus the assembly of the generic type when its one of those"""
        blob = self._b(self._t(TYPESPEC)[i - 1][0])
        asm = None
        if blob[:1] == b"\x15":
            r = _Reader(blob, 2)
            asm = self._tdor_token(r.cu())[1]
        elif blob[:1] in (b"\x11", b"\x12"):
            asm = self._tdor_token(_Reader(blob, 1).cu())[1]
        return self._sigtype(_Reader(blob)), asm

    def _sigtype(self, r):
        e = r.u8()
        if e in PRIM:
            return PRIM[e]
        if e in (0x11, 0x12):
            return self._tdor_token(r.cu())[0]
        if e == 0x0F:
            return self._sigtype(r) + "*"
        if e == 0x10:
            return self._sigtype(r) + "&"
        if e == 0x1D:
            return self._sigtype(r) + "[]"
        if e == 0x14:
            t, rank = self._sigtype(r), r.cu()
            for _ in range(r.cu()):
                r.cu()
            for _ in range(r.cu()):
                r.cu()
            return t + "[" + "," * (rank - 1) + "]"
        if e == 0x15:
            r.u8()
            head = self._tdor_token(r.cu())[0]
            args = [self._sigtype(r) for _ in range(r.cu())]
            return head + "<" + ",".join(args) + ">"
        if e == 0x13:
            return f"!{r.cu()}"
        if e == 0x1E:
            return f"!!{r.cu()}"
        if e in (0x1F, 0x20):
            r.cu()  # modreq and modopt dont change what type it is
            return self._sigtype(r)
        if e in (0x41, 0x45):
            return self._sigtype(r)
        if e == 0x1B:
            self._methodsig(r)
            return "fnptr"
        raise ValueError(f"bad sig element {e:#x}")

    def _methodsig(self, r):
        """(static, generic count, return type, param types)"""
        cc = r.u8()
        gen = r.cu() if cc & 0x10 else 0
        n = r.cu()
        ret = self._sigtype(r)
        return not cc & 0x20, gen, ret, tuple(self._sigtype(r) for _ in range(n))

    # the model

    def _build(self):
        self._tdnames, self._trnames = {}, {}
        self._enclosing = {nested: enc for nested, enc in self._t(NESTEDCLASS)}
        asm = self._t(ASSEMBLY)
        if asm:
            a = asm[0]
            self.name, self.version = self._s(a[7]), ".".join(map(str, a[1:5]))
        else:
            # netmodules have no assembly row. never seen one in a mod but dont crash on it
            self.name, self.version = self._s(self._t(MODULE)[0][1]) if self._t(MODULE) else "", ""
        self.refs = {self._s(r[6]): ".".join(map(str, r[0:4])) for r in self._t(ASSEMBLYREF)}

        tds = self._t(TYPEDEF)
        self.types, self._methods, self._mowner = {}, {}, {}
        for i, row in enumerate(tds):
            full = self._typedef_name(i + 1)
            base = base_asm = None
            tab, idx = self._coded("TypeDefOrRef", row[3])
            if idx:
                base, base_asm = self._tdor(tab, idx)
            methods = []
            for m in self._span(tds, i, 5, METHOD, METHODPTR):
                _, _, flags, name, sig, _ = self._t(METHOD)[m - 1]
                try:
                    static, gen, ret, params = self._methodsig(_Reader(self._b(sig)))
                except (IndexError, ValueError, struct.error):
                    static, gen, ret, params = bool(flags & 0x10), 0, None, None
                meth = Method(self._s(name), params, ret, static, gen)
                methods.append(meth)
                self._methods[m], self._mowner[m] = meth, full
            fields = {}
            for f in self._span(tds, i, 4, FIELD, FIELDPTR):
                flags, name, sig = self._t(FIELD)[f - 1]
                try:
                    r = _Reader(self._b(sig), 1)
                    ftype = self._sigtype(r)
                except (IndexError, ValueError, struct.error):
                    ftype = None
                fields[self._s(name)] = Field(self._s(name), ftype, bool(flags & 0x10))
            self.types.setdefault(full, Type(full, base, base_asm, methods, fields))

        self.type_refs = [self._typeref(i + 1) for i in range(len(self._t(TYPEREF)))]

        # types this dll says live somewhere else. netstandard forwards System.Object to mscorlib like this
        self.forwards, exported = {}, self._t(0x27)

        def exported_name(i, depth=0):
            _, _, name, ns, impl = exported[i - 1]
            tab, idx = self._coded("Implementation", impl)
            if tab == 0x27 and idx and depth < 16:
                outer, asm = exported_name(idx, depth + 1)
                return outer + "+" + self._s(name), asm
            full = f"{self._s(ns)}.{self._s(name)}" if self._s(ns) else self._s(name)
            return full, self._s(self._t(ASSEMBLYREF)[idx - 1][6]) if tab == ASSEMBLYREF and idx else None

        for i in range(len(exported)):
            full, asm = exported_name(i + 1)
            if asm:
                self.forwards[full] = asm

        self.member_refs = []
        for parent, name, sig in self._t(MEMBERREF):
            tab, idx = self._coded("MemberRefParent", parent)
            if tab in (TYPEDEF, TYPEREF, TYPESPEC):
                owner, owner_asm = self._tdor(tab, idx)
                owner = open_head(owner)
            elif tab == METHOD:
                owner, owner_asm = self._mowner.get(idx), self.name
            else:
                owner, owner_asm = "<module>", self._s(self._t(MODULEREF)[idx - 1][0]) if idx else None
            blob = self._b(sig)
            try:
                if blob[:1] == b"\x06":
                    kind, params, ret = "field", None, self._sigtype(_Reader(blob, 1))
                else:
                    kind = "method"
                    _, _, ret, params = self._methodsig(_Reader(blob))
            except (IndexError, ValueError, struct.error):
                kind, params, ret = "field" if blob[:1] == b"\x06" else "method", None, None
            self.member_refs.append(MemberRef(owner, owner_asm, self._s(name), kind, params, ret))

        self.attributes = []
        for parent, typ, val in self._t(CUSTOMATTR):
            ttab, tidx = self._coded("CustomAttributeType", typ)
            if ttab == METHOD:
                atype = self._mowner.get(tidx)
                params = self._methods[tidx].params if tidx in self._methods else None
            elif ttab == MEMBERREF:
                mr = self.member_refs[tidx - 1]
                atype, params = mr.owner, mr.params
            else:
                continue
            ptab, pidx = self._coded("HasCustomAttribute", parent)
            if ptab == TYPEDEF:
                where = ("type", self._typedef_name(pidx), None)
            elif ptab == METHOD:
                m = self._methods.get(pidx)
                where = ("method", self._mowner.get(pidx), m.name if m else None)
            elif ptab == ASSEMBLY:
                where = ("assembly", None, None)
            else:
                where = ("other", None, None)
            args, named = self._attr_value(self._b(val), params)
            self.attributes.append(Attr(atype, *where, args, named))

    # attribute values

    def _attr_value(self, blob, params):
        """(fixed args as (type, value) pairs, named args). a blob that goes bad halfway keeps what it got"""
        args, named = [], {}
        r = _Reader(blob)
        try:
            if params is None or r.fixed("H") != 1:
                return args, named
            for p in params:
                args.append((p, self._elem(r, p)))
            for _ in range(r.fixed("H")):
                r.u8()  # field or property. dont care which
                t = self._fptype(r)
                name = r.ser_string()
                named[name] = self._elem(r, t)
        except (IndexError, ValueError, KeyError, struct.error):
            pass
        return args, named

    def _elem(self, r, t):
        if t in FIXED:
            return r.fixed(FIXED[t])
        if t in ("System.String", "System.Type"):
            return r.ser_string()
        if t.endswith("[]"):
            n = r.fixed("I")
            if n == 0xFFFFFFFF:
                return None
            return [self._elem(r, t[:-2]) for _ in range(n)]
        if t == "System.Object":
            return self._elem(r, self._fptype(r))
        return r.fixed(self._enum_fmt(t))

    def _fptype(self, r):
        e = r.u8()
        if e == 0x1D:
            return self._fptype(r) + "[]"
        if e == 0x50:
            return "System.Type"
        if e == 0x51:
            return "System.Object"
        if e == 0x55:
            return type_name(r.ser_string())
        return PRIM[e]

    def _enum_fmt(self, t):
        # enums from other dlls cant be looked up from here. every one mods use is int sized
        local = self.types.get(t)
        if local and "value__" in local.fields:
            return FIXED.get(local.fields["value__"].type, "i")
        return "i"

    # the heap of string literals that ldstr uses

    def user_strings(self):
        start, size = self._us
        out, p, end = [], start + 1, start + size
        while p < end:
            r = _Reader(self.data, p)
            n = r.cu()
            if n:
                # last byte is a flag and not part of the string
                out.append(self.data[r.p:r.p + n - 1].decode("utf-16-le", "replace"))
            p = r.p + n
        return out

    # what callers actually want

    def attrs(self, *names):
        return [a for a in self.attributes if a.type in names]

    def plugins(self):
        """BepInPlugin attributes as guid/name/version and the class they sit on"""
        out = []
        for a in self.attrs("BepInEx.BepInPlugin"):
            v = [x for _, x in a.args]
            if len(v) == 3:
                out.append({"guid": v[0], "name": v[1], "version": v[2], "class": a.on})
        return out

    def patchers(self):
        """classes the BepInEx preloader would run. a 5.x one is static TargetDLLs and a static
        Patch(AssemblyDefinition) and a 6.x one derives from BasePatcher"""
        out = []
        for t in self.types.values():
            static = {m.name: m for m in t.methods if m.static}
            old = "get_TargetDLLs" in static and any(
                m.name == "Patch" and m.params and m.params[0] and
                m.params[0].rstrip("&") == "Mono.Cecil.AssemblyDefinition" for m in static.values())
            if old or t.base == "BepInEx.Preloader.Core.Patching.BasePatcher":
                out.append(t.full)
        return out

    def dependencies(self):
        """BepInDependency. hard is False for soft ones and min_version is set when the mod gave one"""
        out = []
        for a in self.attrs("BepInEx.BepInDependency"):
            if not a.args or not a.args[0][1]:
                continue
            dep = {"guid": a.args[0][1], "hard": True, "min_version": None, "plugin": a.on}
            if len(a.args) > 1:
                t, v = a.args[1]
                if t == "System.String":
                    dep["min_version"] = v
                elif isinstance(v, int):
                    dep["hard"] = not v & 2  # SoftDependency is 2
            out.append(dep)
        return out

    def incompatibilities(self):
        return [{"guid": a.args[0][1], "plugin": a.on} for a in self.attrs("BepInEx.BepInIncompatibility")
                if a.args and a.args[0][1]]

    def processes(self):
        return [a.args[0][1] for a in self.attrs("BepInEx.BepInProcess") if a.args and a.args[0][1]]

    def patches(self):
        """harmony attribute patches. one entry per target with type/asm/method/method_type/args when known
        and the hook methods and the class. dynamic means TargetMethod picks the target at runtime.
        skips means a prefix returns bool so it can stop the original from running"""
        if self._patches is not None:
            return self._patches
        on_class, on_method = collections.defaultdict(list), collections.defaultdict(list)
        for a in self.attributes:
            ns, _, short = a.type.partition(".") if a.type else ("", "", "")
            if ns not in ("HarmonyLib", "Harmony"):
                continue
            if a.target == "type":
                on_class[a.on].append((short, a))
            elif a.target == "method":
                on_method[a.on, a.member].append((short, a))

        out = []
        for cls in sorted(set(on_class) | {c for c, _ in on_method}):
            base = [a for s, a in on_class.get(cls, []) if s == "HarmonyPatch"]
            t = self.types.get(cls)
            names = list(dict.fromkeys(m.name for m in t.methods)) if t else []
            dynamic = any(n in ("TargetMethod", "TargetMethods") for n in names) or any(
                s in ("HarmonyTargetMethod", "HarmonyTargetMethods")
                for n in names for s, _ in on_method.get((cls, n), []))
            def skips(n):
                return any(m.name == n and m.ret == "System.Boolean" for m in t.methods)

            loose, loose_skips = [], False
            for n in names:
                own = on_method.get((cls, n), [])
                kind = next((s[7:] for s, _ in own if s[7:] in HOOKS), n if n in HOOKS else None)
                mine = [a for s, a in own if s == "HarmonyPatch"]
                if mine:
                    out.append(self._target(base + mine, [kind or n], cls, False, kind == "Prefix" and skips(n)))
                elif kind:
                    loose.append(kind)
                    loose_skips |= kind == "Prefix" and skips(n)
            if base and (loose or dynamic):
                out.append(self._target(base, loose, cls, dynamic, loose_skips))
        self._patches = out
        return out

    @staticmethod
    def _target(attrs, hooks, cls, dynamic, skips):
        info = {}
        for a in attrs:
            strs = [v for t, v in a.args if t == "System.String"]
            for t, v in a.args:
                if t == "System.Type" and v:
                    info["type"], info["asm"] = type_name(v), type_asm(v)
                elif t == "System.Type[]" and v is not None:
                    info["args"] = [type_name(x) for x in v]
                elif t.endswith(".MethodType") and isinstance(v, int):
                    info["method_type"] = METHOD_TYPES.get(v, v)
                elif t.endswith(".ArgumentType[]") and v:
                    info["arg_kinds"] = v
            if len(strs) >= 2:
                # two strings means typeName then methodName
                if strs[0]:
                    info["type"], info["asm"] = type_name(strs[0]), type_asm(strs[0])
                if strs[1]:
                    info["method"] = strs[1]
            elif strs and strs[0]:
                info["method"] = strs[0]
        # ArgumentType Ref and Out are byref and Pointer is a pointer. sigs write those as & and *
        kinds = info.pop("arg_kinds", None)
        if kinds and "args" in info:
            info["args"] = [a + {1: "&", 2: "&", 3: "*"}.get(k, "") if a else a
                            for a, k in zip(info["args"], list(kinds) + [0] * len(info["args"]))]
        info.update(hooks=hooks, cls=cls, dynamic=dynamic, skips=skips)
        return info

    def refs_into(self, asm):
        """type names and member refs this dll uses from another assembly"""
        return sorted({n for n, a in self.type_refs if a == asm}), [m for m in self.member_refs if m.asm == asm]

    def chain(self, type):
        """a type and its bases while they live in this dll. then the first one that doesnt"""
        seen = set()
        while type and type not in seen:
            seen.add(type)
            yield type
            t = self.types.get(type)
            if not t:
                return
            type = open_head(t.base)

    def find(self, type, name, params=None, kind="method"):
        """the Method or Field on a type here or a base here. params None matches any overload"""
        for tn in self.chain(type):
            t = self.types.get(tn)
            if not t:
                return None
            if kind == "field":
                if name in t.fields:
                    return t.fields[name]
                continue
            for m in t.methods:
                if m.name == name and (params is None or m.params == tuple(params)):
                    return m
        return None


def main(argv):
    if not argv:
        print("usage: python3 -m c3ml.meta some.dll ...", file=sys.stderr)
        return 2
    for path in argv:
        try:
            d = Dll.open(path)
        except (OSError, BadImage) as e:
            print(f"{path}: {e}")
            continue
        print(f"{path}\n  {d.name} {d.version}, {len(d.types)} types")
        print("  refs " + " ".join(sorted(d.refs)))
        for p in d.plugins():
            print(f"  plugin {p['guid']} {p['version']} {p['name']!r} on {p['class']}")
        for x in d.dependencies():
            extra = f" >= {x['min_version']}" if x["min_version"] else ""
            print(f"  needs {x['guid']}{extra}" + ("" if x["hard"] else " (soft)"))
        for x in d.incompatibilities():
            print(f"  breaks with {x['guid']}")
        for x in d.processes():
            print(f"  only in {x}")
        for p in d.patches():
            where = f"{p.get('type', '?')}.{p.get('method', '?')}"
            if p.get("method_type"):
                where += f" [{p['method_type']}]"
            if "args" in p:
                where += "(" + ", ".join(map(str, p["args"])) + ")"
            print(f"  patch {where} {'/'.join(p['hooks'])}" + (" dynamic" if p["dynamic"] else "") + f" from {p['cls']}")
        types, members = d.refs_into("Assembly-CSharp")
        if types or members:
            print(f"  uses {len(types)} game types and {len(members)} game members")
    return 0


# python3 -m c3ml.meta some.dll prints what it found
if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
