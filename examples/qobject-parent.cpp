#include <QObject>
#include <QPointer>

#include <iostream>

int main()
{
    QPointer<QObject> child;
    QPointer<QObject> grandchild;
    {
        QObject parent;
        child = new QObject(&parent);
        grandchild = new QObject(child.data());
        if (!child || !grandchild || grandchild->parent() != child.data())
            return 1;
        std::cout << "Before parent destruction: child and grandchild alive\n";
    }
    if (child || grandchild)
        return 1;
    std::cout << "After parent destruction: child and grandchild gone\n";
}
