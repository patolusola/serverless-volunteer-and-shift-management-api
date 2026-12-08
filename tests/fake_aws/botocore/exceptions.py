class ClientError(Exception):
    def __init__(self, code, op="op"):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}
