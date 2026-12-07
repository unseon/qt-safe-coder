void maybeFree(int* p);

int main()
{
    int* p = new int(42);
    int* q = p;
    maybeFree(p);
    return *q;
}
