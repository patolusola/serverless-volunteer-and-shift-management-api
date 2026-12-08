class Cond:
    def __init__(self, parts): self.parts = parts
    def __and__(self, o): return Cond(self.parts + o.parts)
class Key:
    def __init__(self, name): self.name = name
    def eq(self, v): return Cond([(self.name, "eq", v)])
    def begins_with(self, v): return Cond([(self.name, "bw", v)])
    def between(self, a, b): return Cond([(self.name, "between", (a, b))])
