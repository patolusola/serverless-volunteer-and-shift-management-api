import copy
from botocore.exceptions import ClientError

class Table:
    def __init__(self): self.items = {}; self.page = 2
    def _k(self, k): return (k["PK"], k["SK"])
    def get_item(self, Key):
        it = self.items.get(self._k(Key)); return {"Item": copy.deepcopy(it)} if it else {}
    def put_item(self, Item, ConditionExpression=None, **kw):
        k = self._k(Item)
        if ConditionExpression and "attribute_not_exists" in ConditionExpression and k in self.items:
            raise ClientError("ConditionalCheckFailedException")
        self.items[k] = copy.deepcopy(Item)
    def _cond_ok(self, it, cond, names, values):
        if not cond: return True
        names = names or {}; values = values or {}
        for clause in cond.split(" AND "):
            clause = clause.strip()
            if clause.startswith("attribute_not_exists("):
                f = clause[len("attribute_not_exists("):-1]; f = names.get(f, f)
                if it is not None and f in it: return False
            elif clause.startswith("attribute_exists("):
                f = clause[len("attribute_exists("):-1]; f = names.get(f, f)
                if it is None or f not in it: return False
            else:
                left, right = [x.strip() for x in clause.split("=")]
                if it is None or it.get(names.get(left, left)) != values[right]: return False
        return True
    def delete_item(self, Key, **kw):
        self.items.pop(self._k(Key), None)
    def update_item(self, Key, UpdateExpression, ExpressionAttributeValues=None, ConditionExpression=None, ExpressionAttributeNames=None, **kw):
        names = ExpressionAttributeNames or {}; values = ExpressionAttributeValues or {}
        k = self._k(Key)
        if not self._cond_ok(self.items.get(k), ConditionExpression, names, values):
            raise ClientError("ConditionalCheckFailedException")
        it = self.items.setdefault(k, dict(Key))
        expr = UpdateExpression.strip()
        set_part, remove_part = expr, ""
        if expr.startswith("REMOVE "): set_part, remove_part = "", expr[len("REMOVE "):]
        elif " REMOVE " in expr: set_part, remove_part = expr.split(" REMOVE ")
        if set_part:
            for part in set_part[len("SET "):].split(","):
                f, v = [x.strip() for x in part.split("=")]
                it[names.get(f, f)] = copy.deepcopy(values[v])
        for f in [x.strip() for x in remove_part.split(",") if x.strip()]:
            it.pop(names.get(f, f), None)
    def transact_write_items(self, TransactItems):
        for op in TransactItems:   # check all conditions first (all-or-nothing)
            kind, spec = next(iter(op.items()))
            key = self._k(spec["Item"] if kind == "Put" else spec["Key"])
            if not self._cond_ok(self.items.get(key), spec.get("ConditionExpression"),
                                 spec.get("ExpressionAttributeNames", {}), spec.get("ExpressionAttributeValues", {})):
                raise ClientError("TransactionCanceledException")
        for op in TransactItems:
            kind, spec = next(iter(op.items()))
            if kind == "Put": self.items[self._k(spec["Item"])] = copy.deepcopy(spec["Item"])
            else: self.items.pop(self._k(spec["Key"]), None)
    def query(self, KeyConditionExpression, IndexName=None, ScanIndexForward=True, ExclusiveStartKey=None, **kw):
        res = []
        for it in self.items.values():
            ok = True
            for name, op, v in KeyConditionExpression.parts:
                val = it.get(name)
                if val is None or (op == "eq" and val != v) or (op == "bw" and not val.startswith(v)) \
                   or (op == "between" and not (v[0] <= val <= v[1])): ok = False
            if ok: res.append(copy.deepcopy(it))
        sk = "GSI1SK" if IndexName else "SK"
        res.sort(key=lambda i: i[sk], reverse=not ScanIndexForward)
        start = ExclusiveStartKey or 0
        page = res[start:start + self.page]   # tiny pages to exercise pagination
        out = {"Items": page}
        if start + self.page < len(res): out["LastEvaluatedKey"] = start + self.page
        return out

class Meta:
    def __init__(self, t): self.client = t
class Resource:
    def __init__(self): self.t = Table(); self.t.name = "VolunteerManagement"; self.meta = Meta(self.t)
    def Table(self, name): return self.t

class Cognito:
    def __init__(self): self.users = {}; self.calls = []
    def admin_create_user(self, Username, TemporaryPassword, UserAttributes=(), **kw):
        if Username in self.users: raise ClientError("UsernameExistsException")
        if len(TemporaryPassword) < 10: raise ClientError("InvalidPasswordException")
        self.users[Username] = {"enabled": True, "groups": [], "attrs": {a["Name"]: a["Value"] for a in UserAttributes}}
    def admin_add_user_to_group(self, Username, GroupName, **kw): self.users[Username]["groups"].append(GroupName)
    def admin_remove_user_from_group(self, Username, GroupName, **kw): self.users[Username]["groups"].remove(GroupName)
    def admin_delete_user(self, Username, **kw): self.users.pop(Username, None)
    def admin_disable_user(self, Username, **kw): self.users[Username]["enabled"] = False
    def admin_enable_user(self, Username, **kw): self.users[Username]["enabled"] = True
    def admin_user_global_sign_out(self, Username, **kw): self.calls.append(("signout", Username))
    def admin_update_user_attributes(self, Username, UserAttributes, **kw):
        self.users[Username].setdefault("attrs", {}).update({a["Name"]: a["Value"] for a in UserAttributes})
    def admin_set_user_password(self, Username, Password, **kw):
        if len(Password) < 10: raise ClientError("InvalidPasswordException")
        self.calls.append(("setpw", Username))

class SES:
    def __init__(self): self.sent = []; self.fail_next = None
    def send_email(self, FromEmailAddress, Destination, Content):
        to = Destination["ToAddresses"][0]
        if self.fail_next:
            code, self.fail_next = self.fail_next, None
            raise ClientError(code)
        if "unverified" in to: raise ClientError("MessageRejected")
        self.sent.append({"from": FromEmailAddress, "to": to, "subject": Content["Simple"]["Subject"]["Data"],
                          "text": Content["Simple"]["Body"]["Text"]["Data"], "html": Content["Simple"]["Body"]["Html"]["Data"]})

_res = Resource(); _cog = Cognito(); _ses = SES()
def resource(name): return _res
def client(name): return _ses if name == "sesv2" else _cog
