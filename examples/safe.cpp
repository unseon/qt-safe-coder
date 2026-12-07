int main()
{
    int* p = new int(42);
    int* q = p;
    int value = *q;
    delete p;
    return value;
}
